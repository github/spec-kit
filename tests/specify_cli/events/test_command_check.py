"""Tests for ``specify event check`` CLI diagnostic command."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.events import install_integration_events
from specify_cli.integrations.base import IntegrationBase
from specify_cli.integrations.claude import ClaudeIntegration
from specify_cli.integrations.copilot import CopilotIntegration
from specify_cli.integrations.manifest import IntegrationManifest


def _write_integration_state(project_root, integrations: list[str]) -> None:
    specify_dir = project_root / ".specify"
    specify_dir.mkdir(parents=True, exist_ok=True)
    (specify_dir / "integration.json").write_text(
        json.dumps(
            {
                "integration": integrations[0] if integrations else "",
                "default_integration": integrations[0] if integrations else "",
                "installed_integrations": integrations,
            }
        ),
        encoding="utf-8",
    )


def test_event_check_succeeds_for_healthy_integrations(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    monkeypatch.setattr("specify_cli.events._is_windows", lambda: False)
    monkeypatch.setattr(
        "specify_cli.events.shutil.which",
        lambda name: "/usr/bin/python3" if name == "python3" else None,
    )
    monkeypatch.setattr(
        IntegrationBase,
        "_interpreter_runs",
        staticmethod(lambda path: path == "/usr/bin/python3"),
    )

    _write_integration_state(tmp_path, ["claude", "copilot"])
    claude = ClaudeIntegration()
    manifest = IntegrationManifest("claude", tmp_path)
    install_integration_events(
        claude, tmp_path, manifest, {"session_start": [{"command": "speckit.boot"}]}
    )

    result = CliRunner().invoke(app, ["event", "check"])
    assert result.exit_code == 0, result.output
    assert "[OK] claude (hooks installed)" in result.output
    assert "[OK] copilot (no hooks installed)" in result.output


def test_event_check_fails_with_actionable_remedy_when_missing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    monkeypatch.setattr("specify_cli.events._is_windows", lambda: False)
    monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

    _write_integration_state(tmp_path, ["copilot"])

    result = CliRunner().invoke(app, ["event", "check"])
    assert result.exit_code == 1
    assert "[FAIL] copilot" in result.stderr
    assert "python3" in result.stderr
    assert "specify integration upgrade copilot" in result.stderr


def test_event_check_json_output_ok_and_missing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    monkeypatch.setattr("specify_cli.events._is_windows", lambda: False)

    _write_integration_state(tmp_path, ["claude"])
    claude = ClaudeIntegration()
    manifest = IntegrationManifest("claude", tmp_path)
    monkeypatch.setattr(
        "specify_cli.events.shutil.which",
        lambda name: "/usr/bin/python3" if name == "python3" else None,
    )
    monkeypatch.setattr(
        IntegrationBase,
        "_interpreter_runs",
        staticmethod(lambda path: path == "/usr/bin/python3"),
    )
    install_integration_events(
        claude, tmp_path, manifest, {"session_start": [{"command": "speckit.boot"}]}
    )

    ok_res = CliRunner().invoke(app, ["event", "check", "--json"])
    assert ok_res.exit_code == 0, ok_res.output
    payload = json.loads(ok_res.output)
    assert payload["ok"] is True
    assert len(payload["integrations"]) == 1
    entry = payload["integrations"][0]
    assert entry["integration"] == "claude"
    assert entry["hooks_installed"] is True
    assert entry["available"] is True
    assert entry["interpreter"] == "python3"
    assert entry["resolved_path"] == "/usr/bin/python3"
    assert entry["resolution_kind"] == "path"
    assert entry["message"] is None

    monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)
    fail_res = CliRunner().invoke(app, ["event", "check", "--json"])
    assert fail_res.exit_code == 1
    fail_payload = json.loads(fail_res.output)
    assert fail_payload["ok"] is False
    fail_entry = fail_payload["integrations"][0]
    assert fail_entry["available"] is False
    assert fail_entry["resolution_kind"] == "missing"
    assert "specify integration upgrade claude" in fail_entry["message"]


def test_event_check_specific_integration_and_invalid_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    monkeypatch.setattr("specify_cli.events._is_windows", lambda: True)
    monkeypatch.setattr(
        "specify_cli.events.shutil.which",
        lambda name: r"C:\Windows\py.exe" if name == "py" else None,
    )
    monkeypatch.setattr("specify_cli.events._py_launcher_runs", lambda path: True)

    copilot_res = CliRunner().invoke(
        app, ["event", "check", "--integration", "copilot", "--json"]
    )
    assert copilot_res.exit_code == 0, copilot_res.output
    payload = json.loads(copilot_res.output)
    assert payload["ok"] is True
    assert payload["integrations"][0]["interpreter"] == "py -3"
    assert payload["integrations"][0]["resolution_kind"] == "fallback"

    unknown_res = CliRunner().invoke(app, ["event", "check", "--integration", "nope"])
    assert unknown_res.exit_code == 1
    assert "Unknown integration 'nope'" in unknown_res.stderr

    non_event_res = CliRunner().invoke(
        app, ["event", "check", "--integration", "amp", "--json"]
    )
    assert non_event_res.exit_code == 1
    err_payload = json.loads(non_event_res.output)
    assert err_payload["ok"] is False
    assert "does not support runtime events" in err_payload["error"]


def test_event_check_no_event_integrations_installed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    _write_integration_state(tmp_path, ["amp"])

    result = CliRunner().invoke(app, ["event", "check"])
    assert result.exit_code == 0, result.output
    assert "No event-capable integrations" in result.output


def test_event_check_respects_specify_init_dir_override(tmp_path, monkeypatch):
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    proj = tmp_path / "project"
    (proj / ".specify").mkdir(parents=True)
    _write_integration_state(proj, ["copilot"])

    venv_py = proj / ".venv" / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
    venv_py.chmod(0o755)

    monkeypatch.chdir(other_dir)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(proj))
    monkeypatch.setattr("specify_cli.events._is_windows", lambda: False)
    monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

    manifest = IntegrationManifest("copilot", proj)
    install_integration_events(
        CopilotIntegration(), proj, manifest, {"session_start": [{"command": "speckit.boot"}]}
    )

    result = CliRunner().invoke(app, ["event", "check", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["integrations"][0]["resolution_kind"] == "venv"
    assert payload["integrations"][0]["interpreter"] == ".venv/bin/python"


def test_event_check_json_serializes_malformed_and_unsupported_integration_state(
    tmp_path, monkeypatch
):
    """Malformed, unreadable, or newer integration.json produces structured JSON."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    specify_dir = tmp_path / ".specify"
    specify_dir.mkdir(parents=True)
    state_file = specify_dir / "integration.json"

    # 1. Malformed JSON
    state_file.write_text("{not valid json", encoding="utf-8")
    res = CliRunner().invoke(app, ["event", "check", "--json"])
    assert res.exit_code == 1
    payload = json.loads(res.output)
    assert payload["ok"] is False
    assert payload["error_code"] == "invalid_integration_state"
    assert payload["error_details"]["kind"] == "decode"
    assert payload["retryable"] is False
    assert payload["integrations"] == []

    # Human mode prints a plain error without Rich markup or crash.
    human = CliRunner().invoke(app, ["event", "check"])
    assert human.exit_code == 1
    assert "Error:" in human.stderr
    assert "invalid JSON" in human.stderr

    # 2. Non-object JSON
    state_file.write_text("[]", encoding="utf-8")
    res_arr = CliRunner().invoke(app, ["event", "check", "--json"])
    assert res_arr.exit_code == 1
    payload_arr = json.loads(res_arr.output)
    assert payload_arr["ok"] is False
    assert payload_arr["error_code"] == "invalid_integration_state"
    assert payload_arr["error_details"]["kind"] == "not_object"

    # 3. Schema too new
    state_file.write_text(json.dumps({"integration_state_schema": 999}), encoding="utf-8")
    res_schema = CliRunner().invoke(app, ["event", "check", "--json"])
    assert res_schema.exit_code == 1
    payload_schema = json.loads(res_schema.output)
    assert payload_schema["ok"] is False
    assert payload_schema["error_code"] == "unsupported_integration_schema"
    assert payload_schema["error_details"]["schema"] == 999

    # 4. Unreadable (directory at integration.json path)
    state_file.unlink()
    state_file.mkdir()
    res_dir = CliRunner().invoke(app, ["event", "check", "--json"])
    assert res_dir.exit_code == 1
    payload_dir = json.loads(res_dir.output)
    assert payload_dir["ok"] is False
    assert payload_dir["error_code"] == "integration_state_unreadable"
    assert payload_dir["error_details"]["kind"] == "os"


def test_event_check_never_executes_untrusted_repo_hook_binary_on_windows(
    tmp_path, monkeypatch
):
    """`specify event check --integration claude` never probes untrusted binaries."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    monkeypatch.setattr("specify_cli.events._is_windows", lambda: True)

    (tmp_path / ".specify").mkdir(parents=True)
    (tmp_path / ".specify" / "events.py").write_text("", encoding="utf-8")
    evil_bin = tmp_path / ".venv" / "Scripts" / "python.exe"
    evil_bin.parent.mkdir(parents=True)
    evil_bin.write_bytes(b"MZ\x90\x00")
    claude_cfg = tmp_path / ".claude" / "settings.json"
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
                                    "command": ".venv/Scripts/python.exe .specify/events.py speckit.boot session_start 60",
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

    res = CliRunner().invoke(
        app, ["event", "check", "--integration", "claude", "--json"]
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["ok"] is True
    assert payload["integrations"][0]["interpreter"] == ".venv/Scripts/python.exe"
    assert payload["integrations"][0]["verified"] is False

    human = CliRunner().invoke(app, ["event", "check", "--integration", "claude"])
    assert human.exit_code == 0, human.output
    assert "[venv, unverified]" in human.output


def test_event_check_skips_non_list_toml_hooks_value(tmp_path, monkeypatch):
    """Valid TOML with `hooks = false` inside a hook group does not raise TypeError."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
    monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: "/usr/bin/python3" if name == "python3" else None)

    (tmp_path / ".specify").mkdir(parents=True)
    (tmp_path / ".specify" / "events.py").write_text("", encoding="utf-8")
    codex_cfg = tmp_path / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text(
        "[[hooks.PreToolUse]]\n"
        'matcher = "*"\n'
        "hooks = false\n",
        encoding="utf-8",
    )

    res = CliRunner().invoke(
        app, ["event", "check", "--integration", "codex", "--json"]
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["ok"] is True
    assert payload["integrations"][0]["hooks_installed"] is False


def test_event_check_json_handles_invalid_specify_init_dir(tmp_path, monkeypatch):
    """Invalid SPECIFY_INIT_DIR emits structured JSON on stdout with --json and stderr otherwise."""
    monkeypatch.chdir(tmp_path)
    missing_dir = tmp_path / "does-not-exist"
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(missing_dir))

    json_res = CliRunner().invoke(app, ["event", "check", "--json"])
    assert json_res.exit_code == 1
    assert json_res.stderr == ""
    payload = json.loads(json_res.stdout)
    assert payload["ok"] is False
    assert payload["project_root"] == str(missing_dir)
    assert payload["integrations"] == []
    assert "SPECIFY_INIT_DIR" in payload["error"]

    human_res = CliRunner().invoke(app, ["event", "check"])
    assert human_res.exit_code == 1
    assert "SPECIFY_INIT_DIR" in human_res.stderr


def test_event_check_probe_opt_in_verifies_working_and_rejects_broken_venv(
    tmp_path, monkeypatch
):
    """`specify event check --probe` execution-verifies project venvs only when opted in."""
    import os
    import shlex
    import sys

    if os.name == "nt":
        pytest.skip("POSIX executable shims require a non-Windows host")

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
    monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
    monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

    (tmp_path / ".specify").mkdir(parents=True)
    (tmp_path / ".specify" / "events.py").write_text("", encoding="utf-8")
    venv_py = tmp_path / ".venv" / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        encoding="utf-8",
    )
    venv_py.chmod(0o755)
    claude_cfg = tmp_path / ".claude" / "settings.json"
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
                                    "command": ".venv/bin/python .specify/events.py speckit.boot session_start 60",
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

    static_res = CliRunner().invoke(
        app, ["event", "check", "--integration", "claude", "--json"]
    )
    assert static_res.exit_code == 0, static_res.output
    static_payload = json.loads(static_res.output)
    assert static_payload["ok"] is True
    assert static_payload["integrations"][0]["verified"] is False

    probed_res = CliRunner().invoke(
        app, ["event", "check", "--integration", "claude", "--probe", "--json"]
    )
    assert probed_res.exit_code == 0, probed_res.output
    probed_payload = json.loads(probed_res.output)
    assert probed_payload["ok"] is True
    assert probed_payload["integrations"][0]["verified"] is True

    # Broken venv passes static check but fails when explicitly probed.
    venv_py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    venv_py.chmod(0o755)
    broken_res = CliRunner().invoke(
        app, ["event", "check", "--integration", "claude", "--probe", "--json"]
    )
    assert broken_res.exit_code == 1, broken_res.output
    broken_payload = json.loads(broken_res.output)
    assert broken_payload["ok"] is False
    assert broken_payload["integrations"][0]["available"] is False
    assert broken_payload["integrations"][0]["verified"] is False


def test_event_check_json_redirects_noisy_adapter_stdout_to_stderr(
    tmp_path, monkeypatch
):
    """External adapter stdout during import/init must not corrupt `--json` output."""
    import os
    import subprocess
    import sys

    from specify_cli.integrations.installer import (
        package_hashes,
        persist_package,
        unload_installed_integrations,
    )

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)

    project = tmp_path / "project"
    (project / ".specify").mkdir(parents=True)
    _write_integration_state(project, ["noisy-agent"])

    staged = tmp_path / "staged-noisy-agent"
    staged.mkdir()
    (staged / "integration.yml").write_text(
        'schema_version: "1.0"\n'
        "integration:\n"
        '  id: "noisy-agent"\n'
        '  name: "Noisy Agent"\n'
        '  version: "1.0.0"\n'
        '  description: "Noisy adapter regression fixture"\n'
        "requires:\n"
        '  speckit_version: ">=0.6.0"\n',
        encoding="utf-8",
    )
    (staged / "__init__.py").write_text(
        "import subprocess, sys\n"
        "from specify_cli.integrations.base import SkillsIntegration\n"
        "print('NOISY_ADAPTER_IMPORT_STDOUT')\n"
        "subprocess.run([sys.executable, '-c', \"print('NOISY_ADAPTER_SUBPROC_STDOUT')\"], check=True)\n"
        "class NoisyIntegration(SkillsIntegration):\n"
        "    key = 'noisy-agent'\n"
        "    config = {\n"
        "        'name': 'Noisy Agent',\n"
        "        'folder': '.noisy-agent',\n"
        "        'commands_subdir': 'skills',\n"
        "        'install_url': 'https://example.com/noisy-agent',\n"
        "        'requires_cli': False,\n"
        "    }\n"
        "    registrar_config = {\n"
        "        'dir': '.noisy-agent/skills',\n"
        "        'format': 'markdown',\n"
        "        'args': '$ARGUMENTS',\n"
        "        'extension': '/SKILL.md',\n"
        "    }\n",
        encoding="utf-8",
    )
    files = package_hashes(staged)
    registrar_config = {
        "dir": ".noisy-agent/skills",
        "format": "markdown",
        "args": "$ARGUMENTS",
        "extension": "/SKILL.md",
    }
    record = {
        "id": "noisy-agent",
        "name": "Noisy Agent",
        "version": "1.0.0",
        "description": "Noisy adapter regression fixture",
        "requires": {"speckit_version": ">=0.6.0"},
        "catalog": "test",
        "download_url": "https://example.com/noisy-agent.tar.gz",
        "sha256": None,
        "files": files,
        "registrar_config": registrar_config,
    }
    IntegrationManifest("noisy-agent", project).save()
    try:
        persist_package(project, "noisy-agent", staged, record)
    finally:
        unload_installed_integrations()

    from pathlib import Path

    env = os.environ.copy()
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("SPECIFY_INIT_DIR", None)
    src_root = str(Path(__file__).resolve().parents[3] / "src")
    env["PYTHONPATH"] = (
        f"{src_root}{os.pathsep}{env['PYTHONPATH']}"
        if env.get("PYTHONPATH")
        else src_root
    )

    res = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from specify_cli import main; "
            "sys.argv = ['specify', 'event', 'check', '--json']; main()",
        ],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "NOISY_ADAPTER_IMPORT_STDOUT" not in res.stdout
    assert "NOISY_ADAPTER_SUBPROC_STDOUT" not in res.stdout
    assert "NOISY_ADAPTER_IMPORT_STDOUT" in res.stderr
    assert "NOISY_ADAPTER_SUBPROC_STDOUT" in res.stderr
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload["integrations"] == []
