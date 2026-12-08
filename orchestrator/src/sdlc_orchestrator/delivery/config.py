"""Builds, environments and CI, declared in ``.specify/orchestrator/environments.toml``::

    [build]
    command = "python -m build"
    artifact = "dist/app.tar.gz"           # hashed and recorded with the build
    checks = ["unit", "sast"]              # quality checks the build runs (default: every required one)

    [environments.staging]
    url = "https://staging.example.com"
    provision = "terraform -chdir=infra/staging apply -auto-approve"
    deploy = "scripts/deploy.sh"           # gets SDLC_ENV, SDLC_VERSION, SDLC_ARTIFACT, config and secrets
    rollback = "scripts/deploy.sh --rollback"
    health = "curl -fsS https://staging.example.com/health"
    migrate = "alembic upgrade head"
    migrate_check = "alembic check"        # backward-compatibility validation before deploying
    migrations = "migrations/versions"     # files here are the migration plan
    config = { LOG_LEVEL = "info" }        # non-secret, versioned
    secrets = ["DATABASE_URL"]             # names only; see delivery.secrets for where values come from
    infra = ["infra/staging", "docker-compose.yml"]   # hashed into each deployment
    requires = "test"                      # a build must have deployed to test first
    approval = true

    [ci]
    provider = "github"
    install = "pip install 'sdlc-orchestrator @ git+https://github.com/OWNER/REPO#subdirectory=orchestrator'"

Environments are ``dev``, ``test``, ``staging`` and ``prod``. ``prod`` is always
protected: a deployment there needs the environment name typed as
confirmation, an approval by someone other than the requester, and a build
that has already deployed successfully to the environment it requires.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import tomllib
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from ..registry import ENVIRONMENTS

MANIFEST = Path(".specify") / "orchestrator" / "environments.toml"
#: Each environment can only be deployed once the stage that leads into it is released.
STAGE_FOR_ENVIRONMENT = {"dev": "implementation", "test": "integration_testing",
                         "staging": "staging_uat", "prod": "production"}
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_ENV_FIELDS = {"url", "deploy", "rollback", "provision", "health", "health_retries", "health_interval",
               "migrate", "migrate_check", "migrations", "config", "secrets", "infra", "requires", "approval",
               "approve_migrations", "protected", "timeout"}
_RESERVED = re.compile(r"^SDLC_")


class DeliveryConfigError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class BuildSpec:
    command: tuple[str, ...]
    artifact: str | None = None
    checks: tuple[str, ...] | None = None          # None: every required quality check
    timeout: float = 3600.0


@dataclass(frozen=True)
class EnvSpec:
    name: str
    deploy: tuple[str, ...]
    url: str | None = None
    rollback: tuple[str, ...] | None = None
    provision: tuple[str, ...] | None = None
    health: tuple[str, ...] | None = None
    health_retries: int = 3
    health_interval: float = 5.0
    migrate: tuple[str, ...] | None = None
    migrate_check: tuple[str, ...] | None = None
    migrations: str | None = None
    config: dict[str, str] = field(default_factory=dict)
    secrets: tuple[str, ...] = ()
    infra: tuple[str, ...] = ()
    requires: str | None = None
    approval: bool = False
    approve_migrations: bool = False
    protected: bool = False
    timeout: float = 1800.0

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> "EnvSpec":
        data = json.loads(text)
        for k in ("deploy", "rollback", "provision", "health", "migrate", "migrate_check"):
            if data[k] is not None:
                data[k] = tuple(data[k])
        data["secrets"], data["infra"] = tuple(data["secrets"]), tuple(data["infra"])
        return cls(**data)


@dataclass(frozen=True)
class CiSpec:
    provider: str = "github"
    install: str | None = None
    python: str = "3.12"
    branches: tuple[str, ...] = ("main",)


@dataclass(frozen=True)
class DeliveryConfig:
    build: BuildSpec | None
    environments: dict[str, EnvSpec]
    ci: CiSpec


def _command(value: Any, where: str, problems: list[str], required: bool = False) -> tuple[str, ...] | None:
    if value is None:
        if required:
            problems.append(f"{where} is required")
        return None
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{where} must be a non-empty command string")
        return None
    try:
        return tuple(shlex.split(value, posix=os.name != "nt"))
    except ValueError as exc:
        problems.append(f"{where}: {exc}")
        return None


def _rel(value: Any, where: str, problems: list[str]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{where} must be a non-empty path")
        return None
    if any(c in value for c in "\r\n\0\t"):
        problems.append(f"{where} must not contain control characters")
        return None
    p = PurePosixPath(value.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", value):
        problems.append(f"{where} must be a relative path inside the project")
        return None
    return str(p)


def _bool(raw: dict, key: str, default: bool, where: str, problems: list[str]) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        problems.append(f"{where}.{key} must be true or false")
        return default
    return value


def _number(raw: dict, key: str, default: float, where: str, problems: list[str], *, minimum: float) -> float:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < minimum:
        problems.append(f"{where}.{key} must be a number >= {minimum:g}")
        return default
    return value


def parse(data: dict[str, Any]) -> DeliveryConfig:
    problems: list[str] = []
    build = None
    raw_build = data.get("build")
    if raw_build is not None:
        if not isinstance(raw_build, dict):
            problems.append("[build] must be a table")
        else:
            unknown = set(raw_build) - {"command", "artifact", "checks", "timeout"}
            if unknown:
                problems.append(f"build: unknown field(s) {', '.join(sorted(unknown))}")
            checks = raw_build.get("checks")
            if checks is not None and not (isinstance(checks, list) and all(isinstance(c, str) for c in checks)):
                problems.append("build.checks must be a list of quality check keys")
                checks = None
            command = _command(raw_build.get("command"), "build.command", problems, required=True)
            build = BuildSpec(command or (), _rel(raw_build.get("artifact"), "build.artifact", problems),
                              tuple(checks) if checks is not None else None,
                              _number(raw_build, "timeout", 3600, "build", problems, minimum=1))

    envs_raw = data.get("environments", {})
    if not isinstance(envs_raw, dict):
        raise DeliveryConfigError(["[environments] must be a table"])
    envs: dict[str, EnvSpec] = {}
    for name, raw in envs_raw.items():
        where = f"environments.{name}"
        if name not in ENVIRONMENTS or not isinstance(raw, dict):
            problems.append(f"{where}: environments are {', '.join(ENVIRONMENTS)}")
            continue
        before = len(problems)
        unknown = set(raw) - _ENV_FIELDS
        if unknown:
            problems.append(f"{where}: unknown field(s) {', '.join(sorted(unknown))}")
        config = raw.get("config", {})
        if not isinstance(config, dict) or not all(isinstance(k, str) and isinstance(v, (str, int, float, bool))
                                                   for k, v in config.items()):
            problems.append(f"{where}.config must be a table of simple values")
            config = {}
        secrets = raw.get("secrets", [])
        if not isinstance(secrets, list) or not all(isinstance(s, str) and _NAME_RE.match(s) for s in secrets):
            problems.append(f"{where}.secrets must be a list of UPPER_CASE names")
            secrets = []
        for key in [*config, *secrets]:
            if not _NAME_RE.match(key) or _RESERVED.match(key):
                problems.append(f"{where}: {key!r} must be UPPER_CASE and not start with SDLC_")
        overlap = set(config) & set(secrets)
        if overlap:
            problems.append(f"{where}: {', '.join(sorted(overlap))} cannot be both config and secret")
        infra = raw.get("infra", [])
        if not isinstance(infra, list):
            problems.append(f"{where}.infra must be a list of paths")
            infra = []
        infra_paths = tuple(p for p in (_rel(i, f"{where}.infra", problems) for i in infra) if p)
        protected = _bool(raw, "protected", name == "prod", where, problems)
        if name == "prod" and not protected:
            problems.append(f"{where}: prod is always protected")
        requires = raw.get("requires")
        if requires is not None and requires != "" and requires not in ENVIRONMENTS:
            problems.append(f"{where}.requires must be another environment")
        elif requires and ENVIRONMENTS.index(requires) >= ENVIRONMENTS.index(name):
            problems.append(f"{where}.requires must be an earlier environment than {name}")
        retries = raw.get("health_retries", 3)
        if isinstance(retries, bool) or not isinstance(retries, int) or retries < 1:
            problems.append(f"{where}.health_retries must be a whole number >= 1")
            retries = 3
        migrations = _rel(raw.get("migrations"), f"{where}.migrations", problems)
        migrate = _command(raw.get("migrate"), f"{where}.migrate", problems)
        if migrations and not migrate:
            problems.append(f"{where}: 'migrations' needs a 'migrate' command")
        spec = dict(
            name=name, deploy=_command(raw.get("deploy"), f"{where}.deploy", problems, required=True) or (),
            url=raw.get("url") if isinstance(raw.get("url"), str) else None,
            rollback=_command(raw.get("rollback"), f"{where}.rollback", problems),
            provision=_command(raw.get("provision"), f"{where}.provision", problems),
            health=_command(raw.get("health"), f"{where}.health", problems),
            health_retries=retries,
            health_interval=_number(raw, "health_interval", 5.0, where, problems, minimum=0),
            migrate=migrate, migrate_check=_command(raw.get("migrate_check"), f"{where}.migrate_check", problems),
            migrations=migrations, config={k: str(v) for k, v in config.items()}, secrets=tuple(secrets),
            infra=infra_paths, requires=requires or None,
            approval=_bool(raw, "approval", name in ("staging", "prod"), where, problems) or protected,
            approve_migrations=_bool(raw, "approve_migrations", name in ("staging", "prod"), where, problems),
            protected=protected, timeout=_number(raw, "timeout", 1800, where, problems, minimum=1))
        if len(problems) == before:
            envs[name] = EnvSpec(**spec)

    # Default promotion path: dev -> test -> staging -> prod, between configured environments.
    for name, prev in (("test", "dev"), ("staging", "test"), ("prod", "staging")):
        raw = envs_raw.get(name)
        if name in envs and prev in envs and isinstance(raw, dict) and "requires" not in raw:
            envs[name] = replace(envs[name], requires=prev)
    for name, spec in envs.items():
        if spec.requires and spec.requires not in envs:
            problems.append(f"environments.{name}.requires {spec.requires!r} is not configured")

    raw_ci = data.get("ci", {})
    ci = CiSpec()
    if not isinstance(raw_ci, dict):
        problems.append("[ci] must be a table")
    else:
        unknown = set(raw_ci) - {"provider", "install", "python", "branches"}
        if unknown:
            problems.append(f"ci: unknown field(s) {', '.join(sorted(unknown))}")
        if raw_ci.get("provider", "github") != "github":
            problems.append("ci.provider: only 'github' is supported")
        branches = raw_ci.get("branches", ["main"])
        if not isinstance(branches, list) or not all(isinstance(b, str) and b for b in branches):
            problems.append("ci.branches must be a list of branch names")
            branches = ["main"]
        install = raw_ci.get("install")
        if install is not None and (not isinstance(install, str) or "\n" in install):
            problems.append("ci.install must be a one-line command")
            install = None
        ci = CiSpec("github", install, str(raw_ci.get("python", "3.12")), tuple(branches))
    if problems:
        raise DeliveryConfigError(problems)
    return DeliveryConfig(build, envs, ci)


def load(project_root: Path) -> DeliveryConfig:
    path = Path(project_root) / MANIFEST
    if not path.is_file():
        return DeliveryConfig(None, {}, CiSpec())
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise DeliveryConfigError([f"{MANIFEST}: {exc}"]) from exc
    return parse(data)
