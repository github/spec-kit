"""Agent and skill registry: what can do the work, and whether it is fit to.

Sources, merged in this order (later wins per agent):

1. Discovery: every integration in Spec Kit's ``.specify/integration.json``
   ``installed_integrations`` becomes a ``speckit`` agent named after it.
2. The manifest ``.specify/orchestrator/registry.toml``::

       [skills."implement.python"]
       version = "1.2.0"
       description = "Python implementation"
       requires_tools = ["python3"]
       validators = ["pytest -q", "ruff check ."]

       [agents.claude]                # overrides the discovered agent
       kind = "speckit"               # speckit | command | human
       integration = "claude"
       skills = ["implement.python@>=1.0", "implement.react"]
       capacity = 2
       environments = ["dev", "test"]
       requires_tools = ["claude"]

       [agents.pytest-runner]
       kind = "command"
       command = "pytest -q"          # the execution itself; exit 0 = clean
       skills = ["test.unit.pytest"]

Nothing here names a model. Agents are matched to tasks by skill, version,
environment, health and capacity.
"""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

MANIFEST = Path(".specify") / "orchestrator" / "registry.toml"
KINDS = ("speckit", "command", "human")
ENVIRONMENTS = ("dev", "test", "staging", "prod")
DEFAULT_ENVIRONMENTS = ("dev", "test")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_VERSION_RE = re.compile(r"^\d+(\.\d+){0,2}$")
_CONSTRAINT_RE = re.compile(r"^(>=|<=|==|>|<)?\s*(\d+(?:\.\d+){0,2})$")

#: Stage -> the environment its tasks run in. Agents must be allowed there.
STAGE_ENVIRONMENT = {
    "requirements": "dev", "specification": "dev", "ux": "dev", "architecture": "dev",
    "planning": "dev", "implementation": "dev", "unit_testing": "dev",
    "integration_testing": "test", "security_performance": "test", "cicd": "test",
    "staging_uat": "staging", "production": "prod", "maintenance": "prod",
}


class RegistryError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def parse_version(text: str) -> tuple[int, int, int]:
    if not _VERSION_RE.match(text):
        raise ValueError(f"invalid version {text!r}")
    parts = [int(p) for p in text.split(".")] + [0, 0]
    return parts[0], parts[1], parts[2]


def satisfies(version: str, constraint: str | None) -> bool:
    """``constraint`` is a comma-separated list such as ``>=1.2,<2``."""
    if not constraint:
        return True
    have = parse_version(version)
    for clause in constraint.split(","):
        match = _CONSTRAINT_RE.match(clause.strip())
        if not match:
            raise ValueError(f"invalid version constraint {clause!r}")
        op, want = match.group(1) or "==", parse_version(match.group(2))
        ok = {">=": have >= want, "<=": have <= want, "==": have == want,
              ">": have > want, "<": have < want}[op]
        if not ok:
            return False
    return True


@dataclass(frozen=True)
class SkillSpec:
    key: str
    version: str = "1.0.0"
    description: str = ""
    requires_tools: tuple[str, ...] = ()
    validators: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillOffer:
    key: str
    constraint: str | None = None

    @classmethod
    def parse(cls, text: str) -> "SkillOffer":
        key, _, constraint = text.partition("@")
        return cls(key.strip(), constraint.strip() or None)

    def render(self) -> str:
        return self.key + (f"@{self.constraint}" if self.constraint else "")


@dataclass(frozen=True)
class AgentSpec:
    id: str
    kind: str
    integration: str | None = None
    command: str | None = None
    skills: tuple[SkillOffer, ...] = ()
    capacity: int = 1
    environments: tuple[str, ...] = DEFAULT_ENVIRONMENTS
    requires_tools: tuple[str, ...] = ()
    source: str = "manifest"


@dataclass
class Registry:
    skills: dict[str, SkillSpec] = field(default_factory=dict)
    agents: dict[str, AgentSpec] = field(default_factory=dict)


def discover(project_root: Path) -> list[AgentSpec]:
    """One ``speckit`` agent per integration Spec Kit says is installed."""
    try:
        data = json.loads((Path(project_root) / ".specify" / "integration.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    installed = data.get("installed_integrations") if isinstance(data, dict) else None
    if not isinstance(installed, list):
        return []
    return [AgentSpec(id=key, kind="speckit", integration=key, source="discovered")
            for key in installed if isinstance(key, str) and _KEY_RE.match(key)]


def _strs(value: Any, where: str, problems: list[str]) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        problems.append(f"{where} must be a list of strings")
        return ()
    return tuple(value)


def parse_manifest(data: dict[str, Any], base: Iterable[AgentSpec] = ()) -> Registry:
    problems: list[str] = []
    reg = Registry(agents={a.id: a for a in base})

    skills = data.get("skills", {})
    if not isinstance(skills, dict):
        raise RegistryError(["[skills] must be a table"])
    for key, raw in skills.items():
        where = f"skills.{key}"
        if not _KEY_RE.match(key) or not isinstance(raw, dict):
            problems.append(f"{where}: invalid skill key or entry")
            continue
        version = str(raw.get("version", "1.0.0"))
        try:
            parse_version(version)
        except ValueError as exc:
            problems.append(f"{where}: {exc}")
            continue
        reg.skills[key] = SkillSpec(key, version, str(raw.get("description", "")),
                                    _strs(raw.get("requires_tools"), f"{where}.requires_tools", problems),
                                    _strs(raw.get("validators"), f"{where}.validators", problems))

    agents = data.get("agents", {})
    if not isinstance(agents, dict):
        raise RegistryError(["[agents] must be a table"])
    for agent_id, raw in agents.items():
        where = f"agents.{agent_id}"
        if not _KEY_RE.match(agent_id) or not isinstance(raw, dict):
            problems.append(f"{where}: invalid agent id or entry")
            continue
        found = reg.agents.get(agent_id)
        kind = raw.get("kind", found.kind if found else None)
        if kind not in KINDS:
            problems.append(f"{where}.kind must be one of {', '.join(KINDS)}")
            continue
        integration = raw.get("integration", found.integration if found else None)
        command = raw.get("command")
        if kind == "speckit" and not isinstance(integration, str):
            problems.append(f"{where}: a speckit agent needs 'integration'")
        if kind == "command" and not (isinstance(command, str) and command.strip()):
            problems.append(f"{where}: a command agent needs 'command'")
        offers = []
        for text in _strs(raw.get("skills"), f"{where}.skills", problems):
            offer = SkillOffer.parse(text)
            try:
                satisfies("1.0.0", offer.constraint)          # syntax check only
            except ValueError as exc:
                problems.append(f"{where}.skills: {exc}")
                continue
            offers.append(offer)
        capacity = raw.get("capacity", found.capacity if found else 1)
        if not isinstance(capacity, int) or isinstance(capacity, bool) or not 1 <= capacity <= 64:
            problems.append(f"{where}.capacity must be an integer from 1 to 64")
            capacity = 1
        envs = _strs(raw.get("environments"), f"{where}.environments", problems) or DEFAULT_ENVIRONMENTS
        bad_envs = [e for e in envs if e not in ENVIRONMENTS]
        if bad_envs:
            problems.append(f"{where}.environments: unknown {', '.join(bad_envs)}")
        reg.agents[agent_id] = AgentSpec(
            id=agent_id, kind=kind, integration=integration if kind == "speckit" else None,
            command=command if kind == "command" else None, skills=tuple(offers), capacity=capacity,
            environments=envs, requires_tools=_strs(raw.get("requires_tools"), f"{where}.requires_tools", problems),
            source="manifest" if found is None else f"{found.source}+manifest")

    for agent in reg.agents.values():
        for offer in agent.skills:
            if offer.key not in reg.skills:
                problems.append(f"agents.{agent.id} offers unknown skill {offer.key!r}")
    if problems:
        raise RegistryError(problems)
    return reg


def load(project_root: Path) -> Registry:
    """Discovery plus the optional manifest."""
    base = discover(project_root)
    path = Path(project_root) / MANIFEST
    if not path.is_file():
        return Registry(agents={a.id: a for a in base})
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise RegistryError([f"{MANIFEST}: {exc}"]) from exc
    return parse_manifest(data, base)


def check_health(agent: AgentSpec, skills: dict[str, SkillSpec]) -> tuple[str, str | None]:
    """``healthy`` when every declared tool is on PATH; ``unknown`` if none declared."""
    tools = list(agent.requires_tools)
    for offer in agent.skills:
        spec = skills.get(offer.key)
        if spec:
            tools.extend(spec.requires_tools)
    if agent.kind == "command" and agent.command:
        import shlex
        try:
            tools.append(shlex.split(agent.command)[0])
        except (ValueError, IndexError):
            return "unhealthy", "command cannot be parsed"
    if not tools:
        return "unknown", None
    missing = sorted({t for t in tools if shutil.which(t) is None})
    if missing:
        return "unhealthy", "missing tools: " + ", ".join(missing)
    return "healthy", None
