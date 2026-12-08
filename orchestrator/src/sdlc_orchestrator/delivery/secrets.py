"""Secrets per environment, and running environment commands with them.

Values never enter the orchestrator's database, the audit log, events or
``environments.toml``; only their names do. For an environment ``prod`` and a
secret ``DATABASE_URL`` the value comes from, in order:

1. ``.specify/orchestrator/secrets/prod.env`` (``NAME=value`` lines; the file
   must not be readable by group or others, and the directory is git-ignored);
2. the process environment variable ``SDLC_PROD_DATABASE_URL``.

A bare ``DATABASE_URL`` in the environment is never used, so a value meant for
one environment cannot reach another. Commands run for an environment get its
own secrets under their plain names, and no ``SDLC_<ENV>_*`` variable of any
environment. Secret values are replaced with ``***`` in every log written.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from ..domain import OrchestratorError
from ..registry import ENVIRONMENTS

SECRETS_DIR = Path(".specify") / "orchestrator" / "secrets"
_SCOPED = re.compile(r"^SDLC_(%s)_" % "|".join(e.upper() for e in ENVIRONMENTS))
_LINE = re.compile(r"^\s*([A-Z][A-Z0-9_]*)\s*=\s*(.*?)\s*$")
_TAIL = 200_000


def _read_file(path: Path) -> dict[str, str]:
    if os.name != "nt" and path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise OrchestratorError("insecure_secrets_file",
                                f"{path.name} is readable by others; run chmod 600 on it.")
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _LINE.match(line)
        if m:
            value = m.group(2)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[m.group(1)] = value
    return values


def resolve(project_root: Path, environment: str, names: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    """(values, missing names) for one environment."""
    path = Path(project_root) / SECRETS_DIR / f"{environment}.env"
    from_file = _read_file(path) if path.is_file() else {}
    values, missing = {}, []
    for name in names:
        value = from_file.get(name, os.environ.get(f"SDLC_{environment.upper()}_{name}"))
        if value:
            values[name] = value
        else:
            missing.append(name)
    return values, missing


def command_env(config: Mapping[str, str], secrets: Mapping[str, str], extra: Mapping[str, str]) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not _SCOPED.match(k)}
    return {**base, **config, **secrets, **extra}


def redact(text: str, values: Sequence[str]) -> str:
    for value in sorted((v for v in values if len(v) >= 4), key=len, reverse=True):
        text = text.replace(value, "***")
    return text


@dataclass(frozen=True)
class StepResult:
    step: str
    exit_code: int | None
    problem: str | None          # None: exit 0

    @property
    def ok(self) -> bool:
        return self.problem is None


def run_step(step: str, argv: Sequence[str], *, cwd: Path, env: Mapping[str, str], timeout: float,
             log_path: Path, secret_values: Sequence[str] = ()) -> StepResult:
    """Run one command without a shell, appending its redacted output to the log."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(list(argv), cwd=str(cwd), env=dict(env), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        output, code = proc.stdout.decode("utf-8", errors="replace"), proc.returncode
        problem = None if code == 0 else f"{step} exited {code}"
    except subprocess.TimeoutExpired as exc:
        output = (exc.stdout or b"").decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else ""
        code, problem = None, f"{step} timed out after {timeout:.0f}s"
    except OSError as exc:
        output, code, problem = "", None, f"{step} could not start: {exc}"
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(redact(f"$ {step}: {' '.join(argv)}\n{output[-_TAIL:]}", secret_values))
        log.write(f"\n[{step}: {'ok' if problem is None else problem}]\n\n")
    return StepResult(step, code, problem)
