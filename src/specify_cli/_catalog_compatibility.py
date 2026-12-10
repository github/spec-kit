"""Version boundaries shared by remote catalogs and submission checks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import NotRequired, TypedDict

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version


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
