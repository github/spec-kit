"""Explicit interpreter selection and executable native-hook regressions."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from specify_cli.events import _dispatcher_command
from specify_cli.integrations.base import IntegrationBase
from specify_cli.integrations.copilot import CopilotIntegration
from tests.conftest import requires_bash


VARIABLES = {
    "sh": "SPEC_KIT_INTERPRETER_BASH",
    "py": "SPEC_KIT_INTERPRETER_PYTHON",
    "ps": "SPEC_KIT_INTERPRETER_POWERSHELL",
}


def render(*args, **kwargs):
    from specify_cli.interpreters import render_hook_command

    return render_hook_command(*args, **kwargs)


def shell_command(target, command):
    if target == "posix":
        if os.name == "nt":
            pytest.skip("POSIX shell fixture")
        return ["/bin/sh", "-c", command]
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell unavailable")
    if target == "cmd":
        if os.name == "nt":
            return [os.environ["COMSPEC"], "/d", "/c", command]
        encoded = re.search(r"-EncodedCommand ([A-Za-z0-9+/=]+)", command).group(1)
        return [powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
    return [powershell, "-NoProfile", "-NonInteractive", "-Command", command]


@pytest.mark.skipif(os.name != "nt", reason="Native Windows PowerShell 5.1 evidence")
def test_native_windows_hook_host_is_powershell_51():
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "$PSVersionTable.PSVersion.ToString()"],
        capture_output=True, text=True, timeout=30, check=True,
    )
    assert result.stdout.strip().startswith("5.1.")


@pytest.mark.parametrize("found", [False, True])
@pytest.mark.parametrize("selection", ["python", "custom.python", "python.exe"])
def test_windows_execution_resolves_only_absolute_path_candidates(tmp_path, monkeypatch, found, selection):
    from specify_cli.interpreters import resolve_executable

    directory = tmp_path / "intended"
    monkeypatch.setenv("PATH", str(directory))
    monkeypatch.setenv("PATHEXT", ".EXE")
    candidate_name = selection if selection.endswith(".exe") else selection + ".EXE"
    calls = []

    def which(candidate):
        calls.append(candidate)
        assert Path(candidate).is_absolute()
        assert Path(candidate) == directory / candidate_name
        return candidate if found else None

    monkeypatch.setattr(shutil, "which", which)
    if found:
        assert resolve_executable(selection, tmp_path, windows=True) == str(directory / candidate_name)
    else:
        with pytest.raises(FileNotFoundError, match=selection):
            resolve_executable(selection, tmp_path, windows=True)
    assert calls == [str(directory / candidate_name)]


@pytest.mark.parametrize(("selection", "windows"), [("python3", False), ("bin/python.exe", True)])
def test_execution_preserves_posix_names_and_explicit_paths(tmp_path, monkeypatch, selection, windows):
    from specify_cli.interpreters import resolve_executable

    monkeypatch.setattr(shutil, "which", lambda *_: pytest.fail("unexpected PATH lookup"))
    assert resolve_executable(selection, tmp_path, windows=windows) == selection


@pytest.mark.skipif(os.name != "nt", reason="Native Windows executable search")
@pytest.mark.parametrize("surface", ["handler", "opencode"])
@pytest.mark.parametrize("selection", ["", "python", "custom.python"])
def test_windows_event_execution_uses_path_not_cwd(tmp_path, monkeypatch, capsys, surface, selection):
    from specify_cli import events

    intended = tmp_path / "intended"
    shadow = tmp_path / "shadow"
    for environment in (intended, shadow):
        venv.EnvBuilder(with_pip=False).create(environment)
        if selection == "custom.python":
            shutil.copyfile(environment / "Scripts/python.exe", environment / "Scripts/custom.python.exe")
    monkeypatch.setenv("PATH", str(intended / "Scripts") + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv(VARIABLES["py"], selection)
    monkeypatch.chdir(shadow / "Scripts")
    code = "import sys; print(sys.prefix)\n"
    if surface == "handler":
        template = tmp_path / ".specify/templates/commands/demo.md"
        template.parent.mkdir(parents=True)
        template.write_text("---\nscripts:\n  py: scripts/demo.py\n---\n", encoding="utf-8")
        script = tmp_path / ".specify/scripts/demo.py"
        script.parent.mkdir()
        script.write_text(code, encoding="utf-8")
        assert events.resolve_and_run_event_command("speckit.demo", "session_start", "{}", tmp_path) == 0
        assert Path(capsys.readouterr().out.strip()).samefile(intended)
    else:
        node = shutil.which("node")
        if not node:
            pytest.skip("Node unavailable")
        dispatcher = tmp_path / ".specify/events.py"
        dispatcher.parent.mkdir()
        dispatcher.write_text(code, encoding="utf-8")
        plugin = tmp_path / "plugin.ts"
        plugin.write_text(events._build_opencode_plugin(
            {"session_start": [{"command": "speckit.demo"}]},
            {"session_start": "experimental.chat.system.transform"},
        ), encoding="utf-8")
        harness = (
            f"import factory from {json.dumps(plugin.as_uri())};"
            f"const hooks=await factory({{directory:{json.dumps(str(tmp_path))}}});"
            "const output={system:[]};"
            "await hooks['experimental.chat.system.transform']({sessionID:'demo'},output);"
            "console.log(JSON.stringify(output.system));"
        )
        result = subprocess.run(
            [node, "--input-type=module", "-e", harness], capture_output=True,
            text=True, timeout=90, check=False,
        )
        assert result.returncode == 0, result.stderr
        assert Path(json.loads(result.stdout)[0].strip()).samefile(intended)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows executable search")
@pytest.mark.parametrize("target", ["windows", "cmd"])
@pytest.mark.parametrize("selection", ["", "python"])
def test_windows_bare_interpreter_uses_path_not_parent_cwd(tmp_path, target, selection):
    intended = tmp_path / "intended"
    shadow = tmp_path / "shadow"
    for environment in (intended, shadow):
        venv.EnvBuilder(with_pip=False).create(environment)
    root = tmp_path / "project"
    root.mkdir()
    command = render(
        ["-c", "import sys; print(sys.prefix)"],
        target_os=target, project_root=str(root),
    )
    result = subprocess.run(
        shell_command(target, command), cwd=shadow / "Scripts",
        env={
            **os.environ,
            "PATH": str(intended / "Scripts") + os.pathsep + os.environ.get("PATH", ""),
            VARIABLES["py"]: selection,
        },
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).samefile(intended)


@pytest.mark.parametrize(("event", "envelope"), [
    ("session_start", ["hookSpecificOutput", "SessionStart"]),
    ("user_prompt_submit", ["hookSpecificOutput", "BeforeAgent"]),
    ("pre_tool_use", ["suppress"]),
])
def test_gemini_generated_hook_executes_in_native_shell(tmp_path, monkeypatch, event, envelope):
    from specify_cli.events import EVENTS_DISPATCHER_REL, install_integration_events
    from specify_cli.integrations.gemini import GeminiIntegration
    from specify_cli.integrations.manifest import IntegrationManifest

    integration = GeminiIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(
        integration, tmp_path, manifest,
        {event: [{"command": "speckit.demo"}]},
    )
    config = json.loads((tmp_path / integration.events_config_file).read_text(encoding="utf-8"))
    command = config["hooks"][integration.CANONICAL_TO_NATIVE[event]][0]["hooks"][0]["command"]
    (tmp_path / EVENTS_DISPATCHER_REL).write_text(
        "import json,sys\nprint(json.dumps([sys.argv[1:], sys.stdin.read()]))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(VARIABLES["py"], sys.executable)
    result = subprocess.run(
        shell_command("windows" if os.name == "nt" else "posix", command),
        cwd=tmp_path, input='{"native":true}', capture_output=True, text=True,
        timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        ["speckit.demo", event, "60", *envelope],
        '{"native":true}',
    ]


@pytest.mark.parametrize("selection", ["custom-python", "python -I", " "])
def test_python_api_honors_one_override_without_lookup(monkeypatch, selection):
    monkeypatch.setenv(VARIABLES["py"], selection)
    monkeypatch.setattr(shutil, "which", lambda *args: pytest.fail("unexpected PATH probe"))
    assert IntegrationBase.resolve_python_interpreter() == selection


def test_launch_error_preserves_copyable_windows_path():
    from specify_cli.interpreters import interpreter_diagnostic

    executable = r"C:\tools with spaces\python.exe"
    message = interpreter_diagnostic("event command speckit.demo", "py", executable)
    assert executable in message
    assert "speckit.demo" in message and VARIABLES["py"] in message


@pytest.mark.parametrize("kind", VARIABLES)
@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize("override", [None, "", "chosen-executable"])
def test_selection_defaults_and_overrides(monkeypatch, kind, windows, override):
    from specify_cli.interpreters import select_interpreter

    if override is None:
        monkeypatch.delenv(VARIABLES[kind], raising=False)
    else:
        monkeypatch.setenv(VARIABLES[kind], override)
    defaults = {"sh": "bash", "py": "python" if windows else "python3",
                "ps": "powershell.exe" if windows else "pwsh"}
    assert select_interpreter(kind, windows=windows) == (override or defaults[kind])


@pytest.mark.parametrize("kind", VARIABLES)
@pytest.mark.parametrize("location", ["PATH", "relative", "absolute"])
@pytest.mark.parametrize("exists", [False, True])
def test_selection_preserves_paths_without_probing(tmp_path, monkeypatch, kind, location, exists):
    from specify_cli.interpreters import select_interpreter

    binary = tmp_path / "tools with spaces" / "selected"
    if exists:
        binary.parent.mkdir()
        binary.write_text("not an interpreter", encoding="utf-8")
    value = {"PATH": "selected", "relative": "tools with spaces/selected",
             "absolute": str(binary)}[location]
    monkeypatch.setenv(VARIABLES[kind], value)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected probe"))
    expected = str(binary) if location == "relative" else value
    assert select_interpreter(kind, tmp_path) == expected


@pytest.mark.parametrize("layout", ["bin/python", "Scripts/python.exe"])
def test_project_environment_does_not_override_default(tmp_path, monkeypatch, layout):
    interpreter = tmp_path / ".venv" / layout
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("not executable", encoding="utf-8")
    monkeypatch.delenv(VARIABLES["py"], raising=False)
    assert IntegrationBase.resolve_python_interpreter(tmp_path) == (
        "python" if os.name == "nt" else "python3"
    )


@pytest.mark.parametrize("target", ["posix", "windows", "cmd"])
@pytest.mark.parametrize("selection", ["default", "absolute", "relative"])
@pytest.mark.parametrize("exit_code", [0, 7])
def test_native_launch_preserves_selection_arguments_input_and_exit(
    tmp_path, monkeypatch, target, selection, exit_code
):
    root = tmp_path / "project with spaces"
    root.mkdir()
    environment = root / "selected environment"
    venv.EnvBuilder(with_pip=False).create(environment)
    interpreter = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    script = root / "hook.py"
    script.write_text(
        "import json,sys\nfrom pathlib import Path\n"
        "with Path('runs').open('a') as f: f.write('once\\n')\n"
        "print(json.dumps([sys.argv[1:],sys.stdin.read(),sys.prefix]))\n"
        f"sys.exit({exit_code})\n", encoding="utf-8",
    )
    arguments = ["space argument", "percent%PATH%", "ampersand&", "bang!", "quote'\"",
                 "left\u2018right", "a\u201cb\u201d", "", "trailing\\"]
    command = render(["hook.py", *arguments], target_os=target, project_root=str(root))
    if selection == "default":
        monkeypatch.delenv(VARIABLES["py"], raising=False)
        monkeypatch.setenv("PATH", str(interpreter.parent) + os.pathsep + os.environ.get("PATH", ""))
    else:
        monkeypatch.setenv(VARIABLES["py"], str(interpreter.relative_to(root)) if selection == "relative" else str(interpreter))
    result = subprocess.run(
        shell_command(target, command), cwd=tmp_path, env=os.environ.copy(),
        input="payload \u00e9", capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == exit_code, result.stderr
    argv, payload, prefix = json.loads(result.stdout)
    assert argv == arguments
    assert payload == "payload \u00e9"
    assert Path(prefix).samefile(environment)
    assert (root / "runs").read_text().splitlines() == ["once"]


def test_powershell_launch_uses_native_provider_working_directory(tmp_path, monkeypatch):
    from specify_cli.interpreters import powershell_literal

    monkeypatch.setenv(VARIABLES["py"], sys.executable)
    command = render(
        ["-c", "import os; print(os.getcwd())"],
        target_os="windows", project_root="HookProject:\\",
    )
    script = (
        "New-PSDrive -Name HookProject -PSProvider FileSystem "
        f"-Root {powershell_literal(str(tmp_path))} | Out-Null; {command}"
    )
    result = subprocess.run(
        shell_command("windows", script), capture_output=True, text=True,
        timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).samefile(tmp_path)


@pytest.mark.parametrize("target", ["windows", "cmd"])
@pytest.mark.parametrize("delimiter", ["\u201a", "\u201b"])
def test_powershell_quote_lookalikes_stay_literal(tmp_path, monkeypatch, target, delimiter):
    monkeypatch.setenv(VARIABLES["py"], sys.executable)
    argument = f"before{delimiter}; throw 'escaped literal'; #after"
    command = render(
        ["-c", "import json,sys; print(json.dumps(sys.argv[1:]))", argument],
        target_os=target, project_root=str(tmp_path),
    )
    result = subprocess.run(
        shell_command(target, command), capture_output=True, text=True,
        timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [argument]


@pytest.mark.parametrize("target", ["posix", "windows", "cmd"])
@pytest.mark.parametrize("selection", [
    "missing", "python -I", "directory", "not-executable",
    "SpecKitAbsentDrive:/python.exe", "python*",
])
def test_invalid_override_never_falls_back_and_can_be_repaired(tmp_path, monkeypatch, target, selection):
    command = render(["-c", "print('repaired')"], target_os=target, project_root=str(tmp_path))
    if selection in {"directory", "not-executable"}:
        path = tmp_path / selection
        if selection == "directory":
            path.mkdir()
        else:
            path.write_text("not executable", encoding="utf-8")
        selection = str(path)
    monkeypatch.setenv(VARIABLES["py"], selection)
    bad = subprocess.run(shell_command(target, command), capture_output=True, text=True, timeout=30, check=False)
    assert bad.returncode != 0
    assert not bad.stdout
    assert selection in bad.stderr and VARIABLES["py"] in bad.stderr
    assert "retry" in bad.stderr and "interpreter" in bad.stderr.lower()
    monkeypatch.setenv(VARIABLES["py"], sys.executable)
    good = subprocess.run(shell_command(target, command), capture_output=True, text=True, timeout=30, check=False)
    assert good.returncode == 0, good.stderr
    assert good.stdout.strip() == "repaired"


@pytest.mark.parametrize("target", ["posix", "windows", "cmd"])
def test_missing_default_reports_selection_and_override(tmp_path, target):
    command = render(["-c", "print('unexpected')"], target_os=target, project_root=str(tmp_path))
    argv = shell_command(target, command)
    path = str(Path(shutil.which("powershell.exe")).parent) if os.name == "nt" else ""
    result = subprocess.run(
        argv, env={**os.environ, "PATH": path, VARIABLES["py"]: ""},
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode != 0
    assert not result.stdout
    assert ("python" if target != "posix" else "python3") in result.stderr
    assert VARIABLES["py"] in result.stderr and "retry" in result.stderr


def test_cmd_host_is_fixed_while_python_selection_remains_runtime(tmp_path, monkeypatch):
    command = render(["-c", "print('selected')"], target_os="cmd", project_root=str(tmp_path))
    assert command.startswith("powershell.exe ")
    monkeypatch.setenv(VARIABLES["ps"], "missing-powershell-script-interpreter")
    monkeypatch.setenv(VARIABLES["py"], sys.executable)
    result = subprocess.run(
        shell_command("cmd", command), capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "selected"


@pytest.mark.parametrize("target", ["posix", "windows", "cmd"])
def test_runtime_environment_change_and_project_relocation(tmp_path, monkeypatch, target):
    root = tmp_path / "original project"
    dispatcher = root / ".specify/events.py"
    dispatcher.parent.mkdir(parents=True)
    dispatcher.write_text("print('relocated')\n", encoding="utf-8")
    monkeypatch.setenv(VARIABLES["py"], "invalid-generation-value")
    command = _dispatcher_command(CopilotIntegration(), root, "speckit.demo", "stop", target_os=target)
    relocated = tmp_path / "relocated project"
    root.rename(relocated)
    child = relocated / "nested/subdirectory"
    child.mkdir(parents=True)
    monkeypatch.setenv(VARIABLES["py"], sys.executable)
    result = subprocess.run(shell_command(target, command), cwd=child, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "relocated"


@pytest.mark.parametrize("target", ["posix", "windows", "cmd"])
def test_missing_project_root_is_actionable(tmp_path, target):
    command = render([".specify/events.py"], target_os=target, project_root=".")
    result = subprocess.run(shell_command(target, command), cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 127
    assert "project root" in result.stderr and "retry" in result.stderr


@pytest.mark.parametrize("working", [True, False])
@pytest.mark.parametrize("invoke", [True, False])
def test_opencode_uses_runtime_selection_only_when_handler_runs(tmp_path, working, invoke):
    from specify_cli.events import _build_opencode_plugin

    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    project = tmp_path / "project"
    dispatcher = project / ".specify/events.py"
    dispatcher.parent.mkdir(parents=True)
    dispatcher.write_text("print('context-from-hook')\n", encoding="utf-8")
    plugin = tmp_path / "plugin.ts"
    plugin.write_text(_build_opencode_plugin(
        {"session_start": [{"command": "speckit.demo"}]},
        {"session_start": "experimental.chat.system.transform"},
    ), encoding="utf-8")
    harness = (
        f"import factory from {json.dumps(plugin.as_uri())};"
        f"const hooks=await factory({{directory:{json.dumps(str(project))}}});"
        "console.log('factory loaded');"
        f"process.env.SPEC_KIT_INTERPRETER_PYTHON={json.dumps(sys.executable if working else 'missing-runtime-python')};"
        "const output={system:[]};"
        "await hooks['experimental.chat.system.transform']("
        + ("{sessionID:'demo'}" if invoke else "{}") + ",output);"
        "console.log(JSON.stringify(output));"
    )
    result = subprocess.run([node, "--input-type=module", "-e", harness], cwd=tmp_path,
                            capture_output=True, text=True, timeout=90, check=False)
    assert "factory loaded" in result.stdout, result.stderr
    if invoke and not working:
        assert result.returncode != 0
        assert VARIABLES["py"] in result.stderr and "retry" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert ("context-from-hook" in result.stdout) == invoke


@pytest.mark.skipif(os.name == "nt", reason="POSIX harness for Windows PATH candidate selection")
@pytest.mark.parametrize(("selection", "on_path"), [
    ("custom.python", True), ("custom.python.EXE", True), ("custom.python", False),
])
def test_opencode_windows_path_candidates(tmp_path, selection, on_path):
    from specify_cli.events import _build_opencode_plugin

    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    directory = tmp_path / "intended path"
    directory.mkdir()
    executable = (directory if on_path else tmp_path) / "custom.python.EXE"
    executable.symlink_to(sys.executable)
    dispatcher = tmp_path / ".specify/events.py"
    dispatcher.parent.mkdir()
    dispatcher.write_text("print('selected-from-path')\n", encoding="utf-8")
    plugin = tmp_path / "plugin.ts"
    plugin.write_text(_build_opencode_plugin(
        {"session_start": [{"command": "speckit.demo"}]},
        {"session_start": "experimental.chat.system.transform"},
    ), encoding="utf-8")
    harness = (
        f"import factory from {json.dumps(plugin.as_uri())};"
        "Object.defineProperty(process,'platform',{value:'win32'});"
        f"const hooks=await factory({{directory:{json.dumps(str(tmp_path))}}});"
        "const output={system:[]};"
        "await hooks['experimental.chat.system.transform']({sessionID:'demo'},output);"
        "console.log(JSON.stringify(output.system));"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", harness], cwd=tmp_path,
        env={**os.environ, "PATH": str(directory), "PATHEXT": ".EXE", VARIABLES["py"]: selection},
        capture_output=True, text=True, timeout=90, check=False,
    )
    if on_path:
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == ["selected-from-path\n"]
    else:
        assert result.returncode != 0
        assert not result.stdout
        assert VARIABLES["py"] in result.stderr and "retry" in result.stderr


@pytest.mark.parametrize("failure", ["launch", "exit", "timeout"])
def test_opencode_reports_launch_exit_and_timeout_distinctly(tmp_path, failure):
    from specify_cli.events import _build_opencode_plugin

    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    dispatcher = tmp_path / ".specify/events.py"
    dispatcher.parent.mkdir()
    dispatcher.write_text(
        "import sys,time\n"
        + ("time.sleep(30)\n" if failure == "timeout" else "sys.exit(7)\n"),
        encoding="utf-8",
    )
    plugin = tmp_path / "plugin.ts"
    plugin.write_text(_build_opencode_plugin(
        {"session_start": [{"command": "speckit.demo", "timeout": 1}]},
        {"session_start": "experimental.chat.system.transform"},
    ), encoding="utf-8")
    harness = (
        f"import factory from {json.dumps(plugin.as_uri())};"
        f"const hooks=await factory({{directory:{json.dumps(str(tmp_path))}}});"
        "try { await hooks['experimental.chat.system.transform']("
        "{sessionID:'demo'},{system:[]}); process.exitCode=1; }"
        "catch(e) { console.log(e.message); }"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", harness], cwd=tmp_path,
        env={**os.environ, VARIABLES["py"]: "missing-runtime-python" if failure == "launch" else sys.executable},
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "speckit.demo" in result.stdout and "session_start" in result.stdout
    if failure == "launch":
        assert VARIABLES["py"] in result.stdout and "Repair" in result.stdout
    else:
        assert VARIABLES["py"] not in result.stdout and "Repair" not in result.stdout
        assert ("exit status 7" if failure == "exit" else "timed out") in result.stdout


@pytest.mark.parametrize("package", ["missing", "incompatible", "syntax-error", "legacy", "disabled-override-marker"])
def test_dispatcher_requires_selected_environment_package_and_can_be_repaired(tmp_path, package):
    from specify_cli.events import _EVENTS_DISPATCHER_TEMPLATE

    environment = tmp_path / "isolated"
    venv.EnvBuilder(with_pip=False).create(environment)
    interpreter = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    dispatcher = tmp_path / ".specify/events.py"
    dispatcher.parent.mkdir()
    dispatcher.write_text(_EVENTS_DISPATCHER_TEMPLATE, encoding="utf-8")
    package_dir = dispatcher.parent / "specify_cli"
    if package != "missing":
        package_dir.mkdir()
        (package_dir / "__init__.py").write_text("", encoding="utf-8")
        (package_dir / "events.py").write_text(
            "not valid Python !\n" if package == "syntax-error"
            else (
                f"EVENT_SCRIPT_PATH_CONFINEMENT = {package != 'incompatible'}\n"
                + ("EVENT_EXPLICIT_INTERPRETERS = False\n" if package == "disabled-override-marker" else "")
                + "def resolve_and_run_event_command(*args, **kwargs):\n"
                "    print('legacy resolver'); return 0\n"
            ), encoding="utf-8",
        )
    argv = [str(interpreter), str(dispatcher), "speckit.demo", "stop"]
    env = {**os.environ, "PYTHONPATH": "", "PYTHONDONTWRITEBYTECODE": "1"}
    bad = subprocess.run(argv, env=env, input="{}", capture_output=True, text=True, timeout=30, check=False)
    assert bad.returncode == 1
    assert not bad.stdout
    assert "Specify" in bad.stderr and VARIABLES["py"] in bad.stderr
    assert "install" in bad.stderr.lower()
    assert "Traceback" not in bad.stderr
    package_dir.mkdir(exist_ok=True)
    (package_dir / "__init__.py").write_text("", encoding="utf-8")
    (package_dir / "events.py").write_text(
        "EVENT_SCRIPT_PATH_CONFINEMENT = True\n"
        "EVENT_EXPLICIT_INTERPRETERS = True\n"
        "def resolve_and_run_event_command(*args, **kwargs):\n"
        "    print('repaired package'); return 0\n", encoding="utf-8",
    )
    good = subprocess.run(argv, env=env, input="{}", capture_output=True, text=True, timeout=30, check=False)
    assert good.returncode == 0, good.stderr
    assert good.stdout.strip() == "repaired package"


@pytest.mark.parametrize("key", ["copilot", "gemini", "vibe"])
def test_native_deadline_retains_only_handler_cleanup_buffer(tmp_path, key):
    import tomllib
    from specify_cli.events import install_integration_events
    from specify_cli.integrations import get_integration
    from specify_cli.integrations.manifest import IntegrationManifest

    integration = get_integration(key)
    install_integration_events(integration, tmp_path, IntegrationManifest(key, tmp_path),
                               {"pre_tool_use": [{"command": "speckit.demo", "timeout": 1}]})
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
    unit = 1000 if getattr(integration, "events_timeout_unit", "s") == "ms" else 1
    assert deadlines and all(deadline == 6 * unit for deadline in deadlines)


@pytest.mark.parametrize("kind", VARIABLES)
@pytest.mark.parametrize("location", ["PATH", "relative", "absolute"])
@pytest.mark.parametrize("working", [True, False])
def test_event_handler_uses_only_selected_interpreter(
    tmp_path, monkeypatch, capsys, kind, location, working
):
    from specify_cli import events

    template = tmp_path / ".specify/templates/commands/demo.md"
    template.parent.mkdir(parents=True)
    suffix = {"sh": "sh", "py": "py", "ps": "ps1"}[kind]
    template.write_text(
        f"---\nscripts:\n  {kind}: scripts/handler.{suffix} alpha\n---\n", encoding="utf-8"
    )
    script = tmp_path / f".specify/scripts/handler.{suffix}"
    script.parent.mkdir()
    script.touch()
    value = {"PATH": "selected", "relative": "bin with spaces/selected",
             "absolute": str(tmp_path / "absolute selected")}[location]
    monkeypatch.setenv(VARIABLES[kind], value)
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if not working:
            raise FileNotFoundError("missing selected executable")
        return subprocess.CompletedProcess(argv, 7, stdout="handler-output", stderr="handler-error")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(events, "resolve_executable", lambda executable, root: executable)
    result = events.resolve_and_run_event_command("speckit.demo", "stop", "payload", tmp_path, timeout=23)
    assert len(calls) == 1
    expected = str(tmp_path / value) if location == "relative" else value
    assert calls[0][0] == [expected, *(["-File"] if kind == "ps" else []), str(script), "alpha"]
    assert calls[0][1]["input"] == "payload" and calls[0][1]["timeout"] == 23
    captured = capsys.readouterr()
    if working:
        assert result == 7
        assert captured.out == "handler-output" and captured.err == "handler-error"
    else:
        assert result == 1 and not captured.out
        assert expected in captured.err and VARIABLES[kind] in captured.err
        assert "speckit.demo" in captured.err and "retry" in captured.err


@pytest.mark.parametrize("kind", [pytest.param("sh", marks=requires_bash), "py", "ps"])
@pytest.mark.parametrize("exit_code", [0, 2, 7])
@pytest.mark.parametrize("selection", ["default", "override"])
def test_real_event_handler_keeps_input_and_result(tmp_path, monkeypatch, capsys, kind, exit_code, selection):
    from specify_cli import events

    interpreter = {
        "py": sys.executable,
        "sh": shutil.which("bash"),
        "ps": shutil.which("powershell.exe") or shutil.which("pwsh"),
    }[kind]
    if not interpreter:
        pytest.skip(f"{kind} unavailable")
    suffix = {"sh": "sh", "py": "py", "ps": "ps1"}[kind]
    body = {
        "py": f"import sys\nsys.stdout.write(sys.argv[1]+sys.stdin.read())\nsys.exit({exit_code})\n",
        "sh": f'printf "%s" "$1"\nwhile IFS= read -r line; do printf "%s" "$line"; done\nexit {exit_code}\n',
        "ps": f"[Console]::Write($args[0]); [Console]::Write([Console]::In.ReadToEnd()); exit {exit_code}\n",
    }[kind]
    template = tmp_path / ".specify/templates/commands/demo.md"
    template.parent.mkdir(parents=True)
    template.write_text(f"---\nscripts:\n  {kind}: scripts/handler.{suffix} alpha\n---\n", encoding="utf-8")
    script = tmp_path / f".specify/scripts/handler.{suffix}"
    script.parent.mkdir()
    script.write_text(body, encoding="utf-8")
    if selection == "default":
        monkeypatch.delenv(VARIABLES[kind], raising=False)
    else:
        monkeypatch.setenv(VARIABLES[kind], interpreter)
    assert events.resolve_and_run_event_command("speckit.demo", "stop", "payload\n", tmp_path) == exit_code
    assert capsys.readouterr().out.strip() == "alphapayload"


@pytest.mark.skipif(os.name == "nt", reason="POSIX host-shell fixture")
@pytest.mark.parametrize("system", ["Windows_NT", "Linux"])
def test_host_shell_default_uses_runtime_platform(tmp_path, monkeypatch, system):
    binary = tmp_path / "bin"
    binary.mkdir()
    name = "python" if system == "Windows_NT" else "python3"
    (binary / name).symlink_to(sys.executable)
    monkeypatch.delenv(VARIABLES["py"], raising=False)
    monkeypatch.setenv("PATH", str(binary))
    monkeypatch.setenv("OS", system)
    command = render(["-c", "print('runtime default')"], target_os="host", project_root=str(tmp_path))
    result = subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "runtime default\n"
