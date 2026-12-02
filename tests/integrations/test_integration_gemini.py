"""Tests for GeminiIntegration."""

from types import SimpleNamespace

import pytest

from specify_cli.events import _dispatcher_command
from specify_cli.integrations.gemini import GeminiIntegration

from .test_integration_base_toml import TomlIntegrationTests


class TestGeminiIntegration(TomlIntegrationTests):
    KEY = "gemini"
    FOLDER = ".gemini/"
    COMMANDS_SUBDIR = "commands"
    REGISTRAR_DIR = ".gemini/commands"


@pytest.mark.parametrize(("host", "shell"), [("nt", "windows"), ("posix", "host")])
def test_gemini_selects_its_native_hook_shell(tmp_path, monkeypatch, host, shell):
    monkeypatch.setattr("specify_cli.integrations.gemini.os", SimpleNamespace(name=host), raising=False)
    calls = []

    def render(arguments, *, target_os, project_root):
        calls.append(target_os)
        return "native command"

    monkeypatch.setattr("specify_cli.interpreters.render_hook_command", render)
    _dispatcher_command(GeminiIntegration(), tmp_path, "speckit.demo", "session_start")
    assert calls == [shell]
