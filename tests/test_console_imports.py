"""Regression guard: console symbols must remain importable from specify_cli."""
import io
import logging
import os
import subprocess
import sys

import pytest

from specify_cli import (
    console,
    StepTracker,
    select_with_arrows,
)
from specify_cli._console import is_interactive_terminal
from specify_cli._console import logger as console_logger


def test_console_symbols_importable():
    from rich.console import Console
    assert isinstance(console, Console)


def test_console_symbols_available_from_star_import():
    namespace = {}
    exec("from specify_cli import *", namespace)

    for symbol in (
        "console",
        "StepTracker",
        "get_key",
        "select_with_arrows",
        "BannerGroup",
        "show_banner",
        "BANNER",
        "TAGLINE",
    ):
        assert symbol in namespace


def test_step_tracker_instantiable():
    tracker = StepTracker("test")
    tracker.add("step1", "Step One")
    tracker.complete("step1", "done")
    assert tracker.steps[0]["status"] == "done"


def test_select_with_arrows_raises_on_empty_options():
    import pytest
    with pytest.raises(ValueError, match="at least one option"):
        select_with_arrows({})


def test_select_with_arrows_fails_fast_when_stdin_is_not_a_tty(monkeypatch, capsys):
    """Regression for #4152: a missing TTY must error, not block on readchar."""
    import sys

    import pytest
    import typer

    def fail_readkey():
        raise AssertionError("readkey must not be called when stdin is not a TTY")

    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr("specify_cli._console.readchar.readkey", fail_readkey)

    with pytest.raises(typer.Exit) as exc:
        select_with_arrows(
            {"copilot": "GitHub Copilot"},
            "Choose your coding agent integration:",
            "copilot",
            flag_hint="--integration <agent>",
        )

    assert exc.value.exit_code == 1
    captured = capsys.readouterr().out
    assert "stdin is not a TTY" in captured
    assert "--integration <agent>" in captured


def test_select_with_arrows_tty_check_does_not_call_readkey_without_hint(monkeypatch):
    import sys

    import pytest
    import typer

    def fail_readkey():
        raise AssertionError("readkey must not be called when stdin is not a TTY")

    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr("specify_cli._console.readchar.readkey", fail_readkey)

    with pytest.raises(typer.Exit) as exc:
        select_with_arrows({"a": "Option A"}, "Pick one")

    assert exc.value.exit_code == 1


def test_null_device_is_not_an_interactive_terminal():
    """Windows reports ``isatty() == True`` for NUL, which cannot answer a prompt."""
    with open(os.devnull, encoding="utf-8") as null_device:
        assert is_interactive_terminal(null_device) is False


def test_piped_stream_is_not_an_interactive_terminal():
    read_fd, write_fd = os.pipe()
    os.close(write_fd)
    with open(read_fd, encoding="utf-8") as pipe:
        assert is_interactive_terminal(pipe) is False


def test_substituted_stream_without_a_descriptor_keeps_its_own_answer():
    class FakeTty(io.StringIO):
        def isatty(self):
            return True

    assert is_interactive_terminal(FakeTty()) is True


@pytest.mark.skipif(os.name != "nt", reason="Windows console handles")
def test_windows_console_is_an_interactive_terminal():
    """A real console must keep its prompts."""
    # CREATE_NO_WINDOW gives the child its own hidden console as stdin.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from specify_cli._console import is_interactive_terminal\n"
            "sys.exit(42 if is_interactive_terminal(sys.stdin) else 1)",
        ],
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=60,
    )
    assert result.returncode == 42


@pytest.mark.skipif(os.name == "nt", reason="POSIX pseudo-terminals")
def test_posix_pseudo_terminal_is_an_interactive_terminal():
    controller, terminal = os.openpty()
    try:
        with open(terminal, encoding="utf-8") as stream:
            assert is_interactive_terminal(stream) is True
    finally:
        os.close(controller)


def test_step_tracker_refresh_error_is_logged(caplog):
    """Regression: _maybe_refresh must log exceptions instead of silently swallowing."""
    tracker = StepTracker("test")

    def failing_refresh():
        raise RuntimeError("simulated refresh failure")

    tracker.attach_refresh(failing_refresh)
    tracker.add("step1", "Step One")

    with caplog.at_level(logging.DEBUG, logger=console_logger.name):
        tracker.complete("step1", "done")

    assert "Progress tracker refresh failed" in caplog.text
    assert "RuntimeError: simulated refresh failure" in caplog.text
    assert tracker.steps[0]["status"] == "done"
