"""Tests for ``specify event check`` CLI diagnostic command."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from specify_cli import app
from specify_cli.events import install_integration_events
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
