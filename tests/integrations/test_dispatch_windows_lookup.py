"""Portable simulations of documented Windows executable lookup semantics."""

import ntpath
import os
import sys
from types import SimpleNamespace

import pytest

from specify_cli.integrations import _context as dispatch


@pytest.fixture
def windows_lookup(monkeypatch):
    env = {"Path": r"C:\trusted", "PATHEXT": ".CMD;.EXE"}
    files = set()
    fake_sys = SimpleNamespace(version_info=(3, 14))
    fake_os = SimpleNamespace(
        name="nt", path=ntpath, pathsep=";", curdir=".", defpath=r".;C:\bin",
        environ=env, F_OK=os.F_OK, X_OK=os.X_OK,
    )
    location = dispatch.DispatchLocation(r"C:\caller", {"C:": r"C:\caller"})

    def access(path, mode):
        return ntpath.normcase(path) in files

    def which(candidate, **kwargs):
        if fake_sys.version_info < (3, 12):
            return candidate if access(candidate, 0) else None
        extensions = [ext.rstrip(".") for ext in env.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if ext]
        names = [candidate + ext for ext in extensions]
        if not (kwargs.get("mode", os.F_OK | os.X_OK) & os.X_OK) or any(
            candidate.upper().endswith(ext.upper()) for ext in extensions
        ):
            names.insert(0, candidate)
        return next((name for name in names if access(name, 0)), None)

    def needs_cwd(command):
        return "NoDefaultCurrentDirectoryInExePath" not in env

    monkeypatch.setattr(dispatch, "os", fake_os)
    monkeypatch.setattr(dispatch, "sys", fake_sys)
    monkeypatch.setattr(dispatch.shutil, "which", which)
    monkeypatch.setitem(sys.modules, "_winapi", SimpleNamespace(NeedCurrentDirectoryForExePath=needs_cwd))
    return env, files, fake_sys, location


def test_windows_311_literal_dot_keeps_its_path_position(windows_lookup):
    env, files, fake_sys, location = windows_lookup
    fake_sys.version_info = (3, 11)
    env["Path"] = r"C:\trusted;."
    env["PATHEXT"] = ".EXE"
    files.update(map(ntpath.normcase, [r"C:\trusted\agent.EXE", r"C:\caller\agent.EXE"]))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which("agent") == r"C:\trusted\agent.EXE"


def test_windows_pathext_uses_dispatch_snapshot(windows_lookup):
    env, files, _, location = windows_lookup
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    files.update(map(ntpath.normcase, [r"C:\trusted\agent.CMD", r"C:\trusted\agent.EXE"]))
    with dispatch.integration_dispatch(location):
        env["PATHEXT"] = ".EXE;.CMD"
        assert dispatch.dispatch_which("agent") == r"C:\trusted\agent.CMD"


def test_windows_current_directory_policy_uses_dispatch_snapshot(windows_lookup):
    env, files, _, location = windows_lookup
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    env["PATHEXT"] = ".EXE"
    files.update(map(ntpath.normcase, [r"C:\trusted\agent.EXE", r"C:\caller\agent.EXE"]))
    with dispatch.integration_dispatch(location):
        del env["NoDefaultCurrentDirectoryInExePath"]
        assert dispatch.dispatch_which("agent") == r"C:\trusted\agent.EXE"


def test_windows_qualified_suffixed_name_follows_main_pathext(windows_lookup):
    env, files, fake_sys, location = windows_lookup
    env["PATHEXT"] = ".CMD"
    files.update(map(ntpath.normcase, [r"C:\trusted\agent.exe", r"C:\trusted\agent.exe.CMD"]))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(r"C:\trusted\agent.exe") == r"C:\trusted\agent.exe.CMD"
    fake_sys.version_info = (3, 11)
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(r"C:\trusted\agent.exe") == r"C:\trusted\agent.exe"


def test_windows_unrecognized_drive_prefix_does_not_raise(windows_lookup, monkeypatch):
    _, _, _, location = windows_lookup
    splitdrive = ntpath.splitdrive
    monkeypatch.setattr(ntpath, "splitdrive", lambda value: ("1:", "bad") if value == "1:bad" else splitdrive(value))
    assert dispatch._anchored("1:bad", location) == "1:bad"


def test_windows_311_prepends_caller_if_dot_absent(windows_lookup):
    env, files, fake_sys, location = windows_lookup
    fake_sys.version_info = (3, 11)
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    env["PATHEXT"] = ".EXE"
    files.update(map(ntpath.normcase, [r"C:\trusted\agent.EXE", r"C:\caller\agent.EXE"]))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which("agent") == r"C:\caller\agent.EXE"


def test_windows_prepend_policy_is_not_changed_after_snapshot(windows_lookup):
    env, files, _, location = windows_lookup
    env["PATHEXT"] = ".EXE"
    files.update(map(ntpath.normcase, [r"C:\trusted\agent.EXE", r"C:\caller\agent.EXE"]))
    with dispatch.integration_dispatch(location):
        env["NoDefaultCurrentDirectoryInExePath"] = "1"
        assert dispatch.dispatch_which("agent") == r"C:\caller\agent.EXE"


def test_windows_missing_qualified_exe_uses_main_pathext_fallback(windows_lookup):
    env, files, _, location = windows_lookup
    env["PATHEXT"] = ".CMD"
    files.add(ntpath.normcase(r"C:\trusted\agent.exe.CMD"))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(r"C:\trusted\agent.exe") == r"C:\trusted\agent.exe.CMD"


def test_windows_extensionless_override_uses_captured_pathext(windows_lookup):
    env, files, _, location = windows_lookup
    files.update(map(ntpath.normcase, [r"C:\trusted\agent.CMD", r"C:\trusted\agent.EXE"]))
    with dispatch.integration_dispatch(location):
        env["PATHEXT"] = ".EXE;.CMD"
        assert dispatch.dispatch_which(r"C:\trusted\agent") == r"C:\trusted\agent.CMD"


def test_windows_invalid_drive_entry_does_not_hide_valid_directory(windows_lookup):
    env, files, _, location = windows_lookup
    env["Path"] = r"1:bad;C:\trusted"
    env["PATHEXT"] = ".EXE"
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    files.add(ntpath.normcase(r"C:\trusted\agent.EXE"))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which("agent") == r"C:\trusted\agent.EXE"


def test_windows_bare_suffixed_name_uses_main_pathext_fallback(windows_lookup):
    env, files, _, location = windows_lookup
    env["PATHEXT"] = ".CMD"
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    files.update(map(ntpath.normcase, [r"C:\trusted\agent.exe", r"C:\trusted\agent.exe.CMD"]))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which("agent.exe") == r"C:\trusted\agent.exe.CMD"


def test_windows_unrepresentable_caller_path_fails_without_emitting_child_environment(windows_lookup):
    env, _, _, _ = windows_lookup
    env["Path"] = "tools"
    location = dispatch.DispatchLocation(r"C:\semi;colon", {"C:": r"C:\semi;colon"})
    with pytest.raises(dispatch.DispatchPathError, match="PATH.*separator"):
        with dispatch.integration_dispatch(location):
            pytest.fail("must reject before yielding a child environment")


def test_windows_qualified_exact_executable_returns_checked_spelling(windows_lookup, monkeypatch):
    env, files, _, location = windows_lookup
    env["PATHEXT"] = ".EXE;.CMD"
    files.add(ntpath.normcase(r"C:\trusted\agent.exe"))

    def which_roundtrip(candidate, **kwargs):
        candidate = ntpath.join(*ntpath.split(candidate))
        return candidate if ntpath.normcase(candidate) in files else None

    monkeypatch.setattr(dispatch.shutil, "which", which_roundtrip)
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(r"C:\trusted\\agent.exe") == r"C:\trusted\agent.exe"


def test_windows_modern_qualified_extensionless_prefers_pathext(windows_lookup):
    _, files, _, location = windows_lookup
    files.update(map(ntpath.normcase, [r"C:\trusted\agent", r"C:\trusted\agent.CMD"]))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(r"C:\trusted\agent") == r"C:\trusted\agent.CMD"


def test_windows_311_qualified_extensionless_keeps_exact_first(windows_lookup):
    _, files, fake_sys, location = windows_lookup
    fake_sys.version_info = (3, 11)
    files.update(map(ntpath.normcase, [r"C:\trusted\agent", r"C:\trusted\agent.CMD"]))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(r"C:\trusted\agent") == r"C:\trusted\agent"


def test_windows_modern_qualified_extensionless_does_not_use_only_unsuffixed(windows_lookup):
    _, files, _, location = windows_lookup
    files.add(ntpath.normcase(r"C:\trusted\agent"))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(r"C:\trusted\agent") is None


def test_windows_path_lookup_returns_checked_spelling_in_path_entry(windows_lookup, monkeypatch):
    env, files, _, location = windows_lookup
    env["Path"] = "C:\\trusted\\\\"
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    files.add(ntpath.normcase(r"C:\trusted\agent.exe"))

    def which_roundtrip(candidate, **kwargs):
        candidate = ntpath.join(*ntpath.split(candidate))
        return candidate if ntpath.normcase(candidate) in files else None

    monkeypatch.setattr(dispatch.shutil, "which", which_roundtrip)
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which("agent.exe") == r"C:\trusted\agent.exe"


def test_windows_exact_comparison_does_not_collapse_dotdot(windows_lookup, monkeypatch):
    _, _, _, location = windows_lookup
    candidate = r"C:\link\..\bin\\agent.exe"
    monkeypatch.setattr(dispatch.shutil, "which", lambda candidate, **kwargs: r"C:\bin\agent.exe")
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(candidate) is None


def test_windows_311_qualified_extensionless_miss_follows_main(windows_lookup):
    _, files, fake_sys, location = windows_lookup
    fake_sys.version_info = (3, 11)
    files.add(ntpath.normcase(r"C:\trusted\agent.CMD"))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(r"C:\trusted\agent") is None


@pytest.mark.parametrize("route", ["qualified", "path", "qualified-pathext"])
def test_windows_extended_path_returns_the_checked_executable(windows_lookup, monkeypatch, route):
    env, files, _, location = windows_lookup
    env["Path"] = "\\\\?\\C:\\trusted\\\\"
    env["PATHEXT"] = ".CMD;.EXE"
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    expected = r"\\?\C:\trusted\agent.CMD" if route == "qualified-pathext" else r"\\?\C:\trusted\agent.exe"
    files.add(ntpath.normcase(expected))

    def which_roundtrip(candidate, **kwargs):
        candidate = ntpath.join(*ntpath.split(candidate))
        return candidate if ntpath.normcase(candidate) in files else None

    monkeypatch.setattr(dispatch.shutil, "which", which_roundtrip)
    with dispatch.integration_dispatch(location):
        if route == "qualified":
            selected = dispatch.dispatch_which(r"\\?\C:\trusted\\agent.exe")
        elif route == "path":
            selected = dispatch.dispatch_which("agent.exe")
        else:
            selected = dispatch.dispatch_which(r"\\?\C:\trusted\\agent")
    assert selected == expected


def test_windows_311_exact_executable_preserves_checked_spelling(windows_lookup, monkeypatch):
    _, _, fake_sys, location = windows_lookup
    fake_sys.version_info = (3, 11)
    candidate = r"\\?\C:\trusted\\agent.exe"
    monkeypatch.setattr(dispatch.shutil, "which", lambda candidate, **kwargs: candidate)
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(candidate) == candidate


def test_windows_checked_extended_path_does_not_collapse_dotdot(windows_lookup, monkeypatch):
    _, _, _, location = windows_lookup
    candidate = r"\\?\C:\link\..\bin\\agent.exe"
    checked = r"\\?\C:\link\..\bin\agent.exe"
    monkeypatch.setattr(dispatch.shutil, "which", lambda candidate, **kwargs: ntpath.join(*ntpath.split(candidate)))
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(candidate) == checked


@pytest.mark.parametrize(
    ("decoy", "probe_name", "baseline_argv0"),
    [
        (r"C:\trusted\copilot.exe.CMD", "copilot.exe", "copilot.exe"),
        (r"C:\trusted\copilot.cmd.EXE", "copilot.cmd", "copilot.cmd"),
    ],
)
def test_windows_copilot_command_keeps_main_bare_argv(windows_lookup, monkeypatch, decoy, probe_name, baseline_argv0):
    """Main probes via which but passes the selected bare name to the launcher."""
    from specify_cli.integrations import copilot

    env, files, _, location = windows_lookup
    env.update({"Path": r"C:\trusted", "PATHEXT": ".CMD;.EXE", "NoDefaultCurrentDirectoryInExePath": "1"})
    files.add(ntpath.normcase(decoy))
    monkeypatch.setattr(copilot, "os", SimpleNamespace(name="nt", environ=env))
    monkeypatch.setattr(copilot, "shutil", SimpleNamespace(which=lambda name: decoy if name == probe_name else None))
    calls = []

    def run(args, **kwargs):
        calls.append((list(args), kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", run)
    with dispatch.integration_dispatch(location):
        result = copilot.CopilotIntegration().dispatch_command("plan", stream=False)
    assert result["exit_code"] == 0
    assert calls[0][0][0] == baseline_argv0
    assert calls[0][1]["env"]["Path"] == r"C:\trusted"


def test_windows_copilot_prompt_keeps_main_pathext_fallback(windows_lookup, monkeypatch, tmp_path):
    """Main's prompt path resolves the builder's bare name through which."""
    from specify_cli.integrations import copilot
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows.step.prompt import PromptStep

    env, files, _, location = windows_lookup
    env.update({"Path": r"C:\trusted", "PATHEXT": ".CMD;.EXE", "NoDefaultCurrentDirectoryInExePath": "1"})
    decoy = r"C:\trusted\copilot.cmd.EXE"
    files.add(ntpath.normcase(decoy))
    monkeypatch.setattr(copilot, "os", SimpleNamespace(name="nt", environ=env))
    monkeypatch.setattr(copilot, "shutil", SimpleNamespace(which=lambda name: decoy if name == "copilot.cmd" else None))
    impl = copilot.CopilotIntegration()
    monkeypatch.setattr("specify_cli.integrations.get_integration", lambda name: impl)
    calls = []

    def run(args, **kwargs):
        calls.append((list(args), kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", run)
    with dispatch.integration_dispatch(location):
        result = PromptStep._try_dispatch.__wrapped__("hello", "copilot", None, StepContext(project_root=str(tmp_path)))
    assert result["exit_code"] == 0
    assert calls[0][0][0] == decoy


@pytest.mark.parametrize("mode", ["stream", "bounded", "unbounded"])
def test_base_windows_fully_qualified_executable_falls_back_after_lookup_miss(windows_lookup, monkeypatch, mode):
    from specify_cli.integrations._capture import CapturedProcess
    from tests.specify_cli.events.test_json_named import FakeNamedIntegration

    env, files, _, location = windows_lookup
    env["PATHEXT"] = ".CMD"
    executable = r"C:\trusted\agent.exe"
    files.add(ntpath.normcase(executable))
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *args, **kwargs: [executable])
    calls = []

    def run(args, **kwargs):
        calls.append((list(args), kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def capture(args, **kwargs):
        calls.append((list(args), kwargs))
        return CapturedProcess(exit_code=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", run)
    monkeypatch.setattr("specify_cli.integrations.base.run_captured", capture)
    kwargs = {"stream": mode == "stream"}
    if mode == "bounded":
        kwargs["capture_max_bytes"] = 100
    with dispatch.integration_dispatch(location):
        result = impl.dispatch_command("plan", **kwargs)
    assert result["exit_code"] == 0
    assert calls[0][0][0] == executable
    assert calls[0][1]["env"]["PATHEXT"] == ".CMD"


def test_base_windows_qualified_lookup_miss_does_not_substitute_sibling(windows_lookup, monkeypatch):
    from tests.specify_cli.events.test_json_named import FakeNamedIntegration

    env, files, _, location = windows_lookup
    env["PATHEXT"] = ".CMD"
    executable = r"C:\trusted\agent.exe"
    files.update(map(ntpath.normcase, [executable, executable + ".CMD"]))
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *args, **kwargs: [executable])
    monkeypatch.setattr("specify_cli.integrations.base.dispatch_which", lambda name: None)
    calls = []

    def run(args, **kwargs):
        calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", run)
    with dispatch.integration_dispatch(location):
        result = impl.dispatch_command("plan", stream=False)
    assert result["exit_code"] == 0
    assert calls[0][0] == executable


def test_base_windows_missing_absolute_executable_reports_os_error(windows_lookup, monkeypatch):
    from tests.specify_cli.events.test_json_named import FakeNamedIntegration

    env, _, _, location = windows_lookup
    env["PATHEXT"] = ".CMD"
    executable = r"C:\trusted\missing.exe"
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *args, **kwargs: [executable])
    calls = []

    def run(args, **kwargs):
        calls.append(list(args))
        raise FileNotFoundError(2, "OS lookup failed", args[0])

    monkeypatch.setattr("subprocess.run", run)
    with dispatch.integration_dispatch(location), pytest.raises(FileNotFoundError) as error:
        impl.dispatch_command("plan", stream=False)
    assert calls == [[executable]]
    assert error.value.filename == executable
    assert error.value.strerror == "OS lookup failed"


@pytest.mark.parametrize("executable", [r"agent.exe", r".\agent.exe", r"C:agent.exe", r"\agent.exe", r"1:\agent.exe"])
def test_base_windows_relative_or_invalid_executable_does_not_fall_back(windows_lookup, monkeypatch, executable):
    from tests.specify_cli.events.test_json_named import FakeNamedIntegration

    _, _, _, location = windows_lookup
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *args, **kwargs: [executable])
    monkeypatch.setattr("specify_cli.integrations.base.dispatch_which", lambda name: None)
    calls = []
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: calls.append(args))
    with dispatch.integration_dispatch(location), pytest.raises(FileNotFoundError, match="Integration executable not found"):
        impl.dispatch_command("plan", stream=False)
    assert not calls


@pytest.mark.parametrize("executable", [r"C:\trusted\..\agent.exe", r"\\server\share\agent.exe", r"\\?\C:\trusted\agent.exe", r"\\?\UNC\server\share\agent.exe"])
def test_base_windows_absolute_fallback_keeps_original_spelling(windows_lookup, monkeypatch, executable):
    from tests.specify_cli.events.test_json_named import FakeNamedIntegration

    _, _, _, location = windows_lookup
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *args, **kwargs: [executable])
    monkeypatch.setattr("specify_cli.integrations.base.dispatch_which", lambda name: None)
    calls = []

    def run(args, **kwargs):
        calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", run)
    with dispatch.integration_dispatch(location):
        result = impl.dispatch_command("plan", stream=False)
    assert result["exit_code"] == 0
    assert calls == [[executable]]


def test_base_windows_successful_lookup_keeps_main_suffix_order(windows_lookup, monkeypatch):
    from tests.specify_cli.events.test_json_named import FakeNamedIntegration

    env, files, _, location = windows_lookup
    env["PATHEXT"] = ".CMD"
    executable = r"C:\trusted\agent.exe"
    sibling = executable + ".CMD"
    files.update(map(ntpath.normcase, [executable, sibling]))
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *args, **kwargs: [executable])
    calls = []

    def run(args, **kwargs):
        calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", run)
    with dispatch.integration_dispatch(location):
        result = impl.dispatch_command("plan", stream=False)
    assert result["exit_code"] == 0
    assert calls == [[sibling]]


def test_windows_explicit_relative_override_falls_back_to_project_root(windows_lookup):
    env, files, _, _ = windows_lookup
    env["PATHEXT"] = ".CMD;.EXE"
    location = dispatch.DispatchLocation(r"C:\project\nested", {"C:": r"C:\project\nested"})
    project_root = r"C:\project"
    project_cmd = r"C:\project\.\bin\codex.CMD"
    files.add(ntpath.normcase(project_cmd))

    with dispatch.integration_dispatch(location):
        # Project-local fallback resolves backslash and forward-slash relative overrides via PATHEXT.
        assert dispatch.dispatch_which(r".\bin\codex", project_root=project_root) == project_cmd
        fwd = dispatch.dispatch_which("./bin/codex", project_root=project_root)
        assert fwd is not None and ntpath.normcase(fwd) == ntpath.normcase(project_cmd)
        assert dispatch.dispatch_which(r".\bin\missing", project_root=project_root) is None

        # Caller-relative executable still wins when present in both caller and project.
        caller_exe = r"C:\project\nested\.\bin\codex.EXE"
        files.add(ntpath.normcase(caller_exe))
        assert dispatch.dispatch_which(r".\bin\codex", project_root=project_root) == caller_exe


@pytest.mark.parametrize(
    "command",
    [
        "codex",
        r"C:bin\codex",
        r"D:bin\codex",
        r"\bin\codex",
        "/bin/codex",
        r"C:\missing\codex",
        r"\\server\share\codex",
    ],
)
def test_windows_bare_and_non_relative_paths_never_fall_back_to_project_root(
    windows_lookup, command
):
    env, files, _, _ = windows_lookup
    env["Path"] = r"C:\empty"
    env["PATHEXT"] = ".CMD;.EXE"
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    location = dispatch.DispatchLocation(
        r"C:\caller", {"C:": r"C:\caller", "D:": r"D:\other"}
    )
    project_root = r"C:\project"
    files.update(
        map(
            ntpath.normcase,
            [
                r"C:\project\codex.CMD",
                r"C:\project\bin\codex.CMD",
                r"C:\project\.\bin\codex.CMD",
            ],
        )
    )
    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(command, project_root=project_root) is None


def test_windows_311_explicit_relative_override_falls_back_to_project_root(windows_lookup):
    env, files, fake_sys, _ = windows_lookup
    fake_sys.version_info = (3, 11)
    env["PATHEXT"] = ".CMD;.EXE"
    location = dispatch.DispatchLocation(r"C:\project\nested", {"C:": r"C:\project\nested"})
    project_root = r"C:\project"
    project_cmd = r"C:\project\.\bin\codex.cmd"
    files.add(ntpath.normcase(project_cmd))

    with dispatch.integration_dispatch(location):
        assert dispatch.dispatch_which(r".\bin\codex.cmd", project_root=project_root) == project_cmd
        assert dispatch.dispatch_which(r".\bin\codex", project_root=project_root) is None
