"""Exercise the banner through the CLI under different stdout encodings."""

import os
import subprocess
import sys

import pytest

from specify_cli._console import TAGLINE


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
@pytest.mark.parametrize("args,expected", [(["--help"], "Usage:"), (["version"], "CLI Version")])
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
