"""Exercise CLI output under different stdout encodings."""

import io
import os
import subprocess
import sys

import pytest
from rich.console import Console

from specify_cli import _console
from specify_cli._console import TAGLINE, StepTracker


@pytest.mark.parametrize(
    "encoding",
    [
        pytest.param(
            "ascii",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="The Windows CLI entry point reconfigures stdout to UTF-8",
            ),
        ),
        "utf-8",
    ],
)
@pytest.mark.parametrize("args,expected", [
    (["--help"], "Usage:"),
    (["version"], "CLI Version"),
    (["check"], "Specify CLI is ready to use!"),
])
def test_banner_respects_stdout_encoding(encoding, args, expected):
    result = subprocess.run(
        [sys.executable, "-c", "from specify_cli import main; main()", *args],
        check=False,
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": encoding, "COLUMNS": "80"},
        timeout=20,
    )

    assert result.returncode == 0, result.stderr.decode(encoding, errors="replace")
    assert result.stderr == b""
    output = result.stdout.decode(encoding)
    assert TAGLINE in output
    assert expected in output
    assert ("█" in output) == (encoding == "utf-8")


@pytest.mark.parametrize("encoding,filled,hollow", [("ascii", "*", "o"), ("utf-8", "●", "○")])
def test_step_markers_respect_stdout_encoding(encoding, filled, hollow, monkeypatch):
    stdout = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
    monkeypatch.setattr(_console, "console", Console(file=stdout))
    tracker = StepTracker("Steps")
    for status in ("pending", "running", "done", "error", "skipped"):
        tracker.add(status, status)
    tracker.start("running")
    tracker.complete("done")
    tracker.error("error")
    tracker.skip("skipped")

    _console.console.print(tracker.render())
    stdout.flush()

    lines = stdout.buffer.getvalue().decode(encoding).splitlines()[1:]
    assert [line.split()[-2:] for line in lines] == [
        [hollow, "pending"], [hollow, "running"], [filled, "done"], [filled, "error"], [hollow, "skipped"],
    ]
