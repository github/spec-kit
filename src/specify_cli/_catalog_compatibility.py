"""Version boundaries shared by remote catalogs and submission checks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import NotRequired, TypedDict

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version


def catalog_requirement(entry: Mapping[str, object]) -> object:
    """Extract the compatibility range from catalog or manifest metadata."""
    requires = entry.get("requires")
    return requires.get("speckit_version") if isinstance(requires, Mapping) else None


def catalog_release_metadata(entry: Mapping[str, object]) -> dict[str, dict[str, str]]:
    """Keep only the selected release's compatibility data for offline info."""
    catalog = entry.get("_catalog_name")
    version = entry.get("version")
    requirement = catalog_requirement(entry)
    if not isinstance(catalog, str) or not catalog.strip():
        return {}
    if not isinstance(version, str) or not version or not isinstance(requirement, str) or not requirement:
        return {}
    return {"catalog_release": {
        "catalog": catalog.strip(), "version": version, "speckit_version": requirement,
    }}


def catalog_install_source(
    catalog_name: str | None, release: dict[str, str] | None,
) -> dict[str, object] | str:
    """Build a preset or extension registry source, including a matching release if known."""
    if not isinstance(catalog_name, str) or not catalog_name.strip():
        return "local"
    source: dict[str, object] = {"kind": "catalog", "catalog": catalog_name.strip()}
    if release and release.get("catalog") == source["catalog"]:
        source["catalog_release"] = release
    return source


def saved_catalog_requirement(source: Mapping[str, object], version: object) -> str | None:
    """Ignore legacy, malformed, or stale metadata from a different source or release."""
    release = source.get("catalog_release")
    catalog = source.get("catalog", source.get("catalog_name"))
    if not isinstance(catalog, str) or not catalog or not isinstance(release, Mapping):
        return None
    if release.get("catalog") != catalog or not isinstance(version, str) or not version:
        return None
    saved_version = release.get("version")
    if not isinstance(saved_version, str):
        return None
    if saved_version != version:
        try:
            if Version(saved_version) != Version(version):
                return None
        except InvalidVersion:
            return None
    requirement = release.get("speckit_version")
    return requirement if isinstance(requirement, str) else None


def _successor(release: tuple[int, ...], epoch: int) -> Version:
    prefix = ".".join(str(part) for part in (*release[:-1], release[-1] + 1))
    return Version(f"{epoch}!{prefix}")


def _upper_bound(specifiers: SpecifierSet) -> tuple[Version, bool] | None:
    """Return the tightest upper endpoint and whether it is included."""
    bounds: list[tuple[Version, bool]] = []
    for specifier in specifiers:
        operator, value = specifier.operator, specifier.version
        if operator == "==" and value.endswith(".*"):
            prefix = Version(value[:-2])
            bounds.append((_successor(prefix.release, prefix.epoch), False))
        elif operator in {"~=", "<", "<=", "==", "==="}:
            version = Version(value)
            if operator == "~=":
                bounds.append((_successor(version.release[:-1], version.epoch), False))
            else:
                bounds.append((version, operator != "<"))
    return min(bounds, default=None)


def validate_catalog_constraint(requirement: object, cli_version: str) -> None:
    """Require a catalog constraint capped before the CLI's next major version."""
    if not isinstance(requirement, str) or not requirement.strip():
        raise ValueError("requires.speckit_version must be a non-empty version range")
    try:
        specifiers = SpecifierSet(requirement)
        upper = _upper_bound(specifiers)
    except (InvalidSpecifier, InvalidVersion) as exc:
        raise ValueError(f"Invalid requires.speckit_version: {requirement!r}") from exc
    next_major = Version(f"{Version(cli_version).major + 1}.0.0")
    if upper is None or upper > (next_major, False):
        raise ValueError(
            f"requires.speckit_version must exclude {next_major} and later versions"
        )


def validate_catalog_submission(catalog_requirement: object, manifest_requirement: object, cli_version: str) -> None:
    """Validate the bound and the manifest match for a new catalog submission."""
    validate_catalog_constraint(catalog_requirement, cli_version)
    if catalog_requirement != manifest_requirement:
        raise ValueError("Catalog requires.speckit_version must match the published manifest")


def matches_legacy_catalog_cap(
    catalog_requires: Mapping[str, object],
    manifest_requires: Mapping[str, object],
    cli_version: str,
) -> bool:
    """Accept the exact 1.x migration cap on an otherwise unchanged descriptor."""
    if not isinstance(catalog_requires, Mapping) or not isinstance(manifest_requires, Mapping):
        return False
    catalog_range = catalog_requires.get("speckit_version")
    manifest_range = manifest_requires.get("speckit_version")
    if not isinstance(catalog_range, str) or not isinstance(manifest_range, str):
        return False
    try:
        if Version(cli_version).major != 1:
            return False
        manifest = SpecifierSet(manifest_range)
        capped = manifest & SpecifierSet("<2.0.0")
        if _upper_bound(manifest) is not None or SpecifierSet(catalog_range) != capped:
            return False
    except (InvalidSpecifier, InvalidVersion):
        return False
    return dict(catalog_requires) == {**manifest_requires, "speckit_version": catalog_range}


class CompatibilityWarning(TypedDict):
    code: str
    message: str
    bundle_id: NotRequired[str]


def compatibility_warnings(
    cli_version: str,
    catalog_requirement: object,
    *,
    manifest_requirement: object = None,
) -> list[CompatibilityWarning]:
    """Describe 1.x compatibility issues without changing install decisions."""
    try:
        host = Version(cli_version)
    except InvalidVersion:
        return []
    if host.major != 1:
        return []

    warnings: list[CompatibilityWarning] = []
    catalog = None
    if isinstance(catalog_requirement, str) and catalog_requirement:
        try:
            catalog = SpecifierSet(catalog_requirement)
        except InvalidSpecifier:
            warnings.append({
                "code": "invalid-catalog-range",
                "message": f"Invalid Spec Kit catalog range {catalog_requirement!r}.",
            })
        else:
            if not catalog.contains(host, prereleases=True):
                warnings.append({
                    "code": "catalog-excludes-installed-version",
                    "message": f"The catalog requires Spec Kit {catalog_requirement}. Installed version is {cli_version}.",
                })
    if manifest_requirement is None:
        return warnings

    try:
        manifest = SpecifierSet(str(manifest_requirement))
        if _upper_bound(manifest) is None:
            warnings.append({
                "code": "manifest-has-no-upper-bound",
                "message": "The published manifest has no upper bound for its Spec Kit version range.",
            })
    except (InvalidSpecifier, InvalidVersion):
        return warnings  # Manifest loaders report invalid requirements themselves.
    if catalog is not None and catalog != manifest:
        effective = catalog & manifest
        warnings.append({
            "code": "catalog-manifest-range-mismatch",
            "message": f"The catalog and manifest differ. Their shared Spec Kit range is {effective}.",
        })
    return warnings
