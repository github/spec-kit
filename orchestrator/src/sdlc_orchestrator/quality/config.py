"""Quality checks, declared in ``.specify/orchestrator/quality.toml``::

    [checks.unit]
    kind = "unit"                      # see KINDS
    stage = "unit_testing"             # the stage whose gate this check guards
    command = "pytest -q --junitxml=.specify/orchestrator/reports/unit.xml"
    format = "junit"                   # junit | sarif | exit_code
    report = ".specify/orchestrator/reports/unit.xml"
    coverage = ".specify/orchestrator/reports/coverage.xml"   # Cobertura XML or LCOV
    min_coverage = 80                  # percent of lines
    min_tests = 1                      # fewer executed tests fail the check
    validate_tasks_in = ["implementation", "unit_testing"]    # also run after every task there
    failure_severity = "high"          # severity of a failing test as a defect
    block_at = "high"                  # open defects at or above this block the gate
    remediate_at = "high"              # ... and get a remediation task ("none" for never)
    remediation_stage = "implementation"
    remediation_skill = "implement.python"
    generate = { skill = "test.unit", title = "Write unit tests for new code" }

    [checks.sast]
    kind = "static_analysis"
    stage = "security_performance"
    command = "semgrep --sarif --output .specify/orchestrator/reports/semgrep.sarif"
    format = "sarif"
    report = ".specify/orchestrator/reports/semgrep.sarif"

Commands run without a shell, in the project directory. Nothing here names a
tool the orchestrator depends on: any command that writes a JUnit or SARIF
report (or only sets its exit code) can be a check.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ..domain import STAGE_BY_KEY

MANIFEST = Path(".specify") / "orchestrator" / "quality.toml"
KINDS = ("unit", "integration", "functional", "e2e", "api", "ui", "regression", "security",
         "static_analysis", "dependency_scan", "performance", "accessibility")
FORMATS = ("junit", "sarif", "exit_code")
SEVERITIES = ("info", "low", "medium", "high", "critical")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_FIELDS = {"kind", "stage", "command", "format", "report", "coverage", "min_tests", "min_coverage",
           "validate_tasks_in", "failure_severity", "block_at", "remediate_at", "remediation_stage",
           "remediation_skill", "required", "ok_exit_codes", "timeout", "generate"}


class QualityConfigError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def severity_rank(severity: str) -> int:
    return SEVERITIES.index(severity)


@dataclass(frozen=True)
class CheckSpec:
    key: str
    kind: str
    stage: str
    command: tuple[str, ...]
    format: str
    report: str | None = None
    coverage: str | None = None
    min_tests: int = 0
    min_coverage: float | None = None
    validate_tasks_in: tuple[str, ...] = ()
    failure_severity: str = "high"
    block_at: str = "high"
    remediate_at: str | None = "high"
    remediation_stage: str = "implementation"
    remediation_skill: str | None = None
    required: bool = True
    ok_exit_codes: tuple[int, ...] = (0,)
    timeout: float = 1800.0
    generate_skill: str | None = None
    generate_title: str | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> "CheckSpec":
        data = json.loads(text)
        for name in ("command", "validate_tasks_in", "ok_exit_codes"):
            data[name] = tuple(data[name])
        return cls(**data)


def _path(value: Any, where: str, problems: list[str]) -> str | None:
    """A project-relative POSIX path that cannot escape the project."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{where} must be a non-empty string")
        return None
    if any(c in value for c in "\r\n\0\t"):
        problems.append(f"{where} must not contain control characters")
        return None
    p = PurePosixPath(value.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", value):
        problems.append(f"{where} must be a relative path inside the project")
        return None
    return str(p)


def _severity(value: Any, where: str, problems: list[str], default: str | None) -> str | None:
    if value is None:
        return default
    if value not in SEVERITIES:
        problems.append(f"{where} must be one of {', '.join(SEVERITIES)}")
        return default
    return value


def _stage(value: Any, where: str, problems: list[str]) -> str | None:
    if value not in STAGE_BY_KEY:
        problems.append(f"{where}: unknown stage {value!r}")
        return None
    return value


def parse_manifest(data: dict[str, Any]) -> dict[str, CheckSpec]:
    checks = data.get("checks", {})
    if not isinstance(checks, dict):
        raise QualityConfigError(["[checks] must be a table"])
    problems: list[str] = []
    out: dict[str, CheckSpec] = {}
    for key, raw in checks.items():
        where = f"checks.{key}"
        if not _KEY_RE.match(key) or not isinstance(raw, dict):
            problems.append(f"{where}: invalid check key or entry")
            continue
        before = len(problems)
        unknown = set(raw) - _FIELDS
        if unknown:
            problems.append(f"{where}: unknown field(s) {', '.join(sorted(unknown))}")
        kind = raw.get("kind")
        if kind not in KINDS:
            problems.append(f"{where}.kind must be one of {', '.join(KINDS)}")
        stage = _stage(raw.get("stage"), f"{where}.stage", problems)
        command: tuple[str, ...] = ()
        if not isinstance(raw.get("command"), str) or not raw["command"].strip():
            problems.append(f"{where}.command must be a non-empty string")
        else:
            try:
                command = tuple(shlex.split(raw["command"], posix=os.name != "nt"))
            except ValueError as exc:
                problems.append(f"{where}.command: {exc}")
        fmt = raw.get("format", "junit")
        if fmt not in FORMATS:
            problems.append(f"{where}.format must be one of {', '.join(FORMATS)}")
        report = _path(raw.get("report"), f"{where}.report", problems)
        if fmt in ("junit", "sarif") and report is None and "report" not in raw:
            problems.append(f"{where}: format {fmt} needs 'report'")
        if fmt == "exit_code" and report is not None:
            problems.append(f"{where}: format exit_code takes no 'report'")
        coverage = _path(raw.get("coverage"), f"{where}.coverage", problems)
        min_coverage = raw.get("min_coverage")
        if min_coverage is not None:
            if isinstance(min_coverage, bool) or not isinstance(min_coverage, (int, float)) \
                    or not 0 <= min_coverage <= 100:
                problems.append(f"{where}.min_coverage must be a number from 0 to 100")
            elif coverage is None:
                problems.append(f"{where}: min_coverage needs a 'coverage' report")
        min_tests = raw.get("min_tests", 1 if fmt == "junit" else 0)
        if isinstance(min_tests, bool) or not isinstance(min_tests, int) or min_tests < 0:
            problems.append(f"{where}.min_tests must be a whole number >= 0")
        if min_tests and fmt != "junit":
            problems.append(f"{where}: min_tests needs format junit")
        tasks_in = raw.get("validate_tasks_in", [])
        if not isinstance(tasks_in, list):
            problems.append(f"{where}.validate_tasks_in must be a list of stages")
            tasks_in = []
        for s in tasks_in:
            _stage(s, f"{where}.validate_tasks_in", problems)
        remediation_stage = _stage(raw.get("remediation_stage", "implementation"),
                                   f"{where}.remediation_stage", problems)
        codes = raw.get("ok_exit_codes", [0, 1] if fmt in ("junit", "sarif") else [0])
        if not isinstance(codes, list) or not codes or not all(
                isinstance(c, int) and not isinstance(c, bool) for c in codes):
            problems.append(f"{where}.ok_exit_codes must be a non-empty list of integers")
            codes = [0]
        timeout = raw.get("timeout", 1800)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            problems.append(f"{where}.timeout must be a positive number of seconds")
        generate = raw.get("generate")
        gen_skill = gen_title = None
        if generate is not None:
            if not isinstance(generate, dict) or not isinstance(generate.get("title"), str) \
                    or not generate["title"].strip():
                problems.append(f"{where}.generate needs a 'title' (and optionally a 'skill')")
            else:
                gen_title, gen_skill = generate["title"].strip(), generate.get("skill")
        required = raw.get("required", True)
        if not isinstance(required, bool):
            problems.append(f"{where}.required must be true or false")
        block_at = _severity(raw.get("block_at"), f"{where}.block_at", problems, "high")
        remediate_at = None if raw.get("remediate_at") == "none" else \
            _severity(raw.get("remediate_at"), f"{where}.remediate_at", problems, block_at)
        if len(problems) > before:
            continue
        out[key] = CheckSpec(
            key=key, kind=kind, stage=stage, command=command, format=fmt, report=report, coverage=coverage,
            min_tests=min_tests, min_coverage=float(min_coverage) if min_coverage is not None else None,
            validate_tasks_in=tuple(tasks_in),
            failure_severity=_severity(raw.get("failure_severity"), f"{where}.failure_severity", problems, "high"),
            block_at=block_at, remediate_at=remediate_at, remediation_stage=remediation_stage,
            remediation_skill=raw.get("remediation_skill"), required=required,
            ok_exit_codes=tuple(codes), timeout=float(timeout),
            generate_skill=gen_skill, generate_title=gen_title)
    if problems:
        raise QualityConfigError(problems)
    return out


def load(project_root: Path) -> dict[str, CheckSpec]:
    path = Path(project_root) / MANIFEST
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise QualityConfigError([f"{MANIFEST}: {exc}"]) from exc
    return parse_manifest(data)
