"""Provenance of generated extension skills and their registry hashes."""

from __future__ import annotations

from pathlib import Path

from ..integrations._outputs import read_output


def registry_output_hashes(project_root: Path) -> dict[str, str]:
    """Collect output hashes that the extension registry already records.

    Generic artifacts and copied skill resources have their own ownership
    hashes. Returned keys use the registered-output format: project-relative,
    or starting with ``~/`` for the home directory.
    """
    from . import ExtensionRegistry
    from ._skill_resources import recorded_resource_hashes

    hashes: dict[str, str] = {}
    registry = ExtensionRegistry(project_root / ".specify" / "extensions")
    for metadata in registry.list().values():
        generic = metadata.get("generic_artifact_hashes")
        resources = recorded_resource_hashes(metadata)
        for prefix, records in (
            ("", generic if isinstance(generic, dict) else {}),
            ("", resources.get("project", {})),
            ("~/", resources.get("home", {})),
        ):
            hashes.update({
                f"{prefix}{path}": value for path, value in records.items()
                if isinstance(path, str) and isinstance(value, str)
            })
    return hashes


def skill_replaced_by_preset(project_root: Path, skill_file: Path) -> bool:
    """Whether a preset or project override currently supplies this skill."""
    from ..agents import CommandRegistrar

    content = read_output(project_root, skill_file)
    if content is None:
        return False
    try:
        frontmatter, _ = CommandRegistrar.parse_frontmatter(content.decode("utf-8"))
    except UnicodeDecodeError:
        return False
    metadata = frontmatter.get("metadata")
    source = metadata.get("source") if isinstance(metadata, dict) else None
    return isinstance(source, str) and source.startswith(("preset:", "override:"))
