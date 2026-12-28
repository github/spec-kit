"""Workflow function discovery and digest-pinned archive selection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from packaging.version import InvalidVersion, Version

from ...._file_policy import ProjectPolicyError, project_files
from ....file_helper import FileHelperError
from ..._package_catalog import (
    PackageCatalog,
    PackageCatalogError,
    PackageCatalogValidationError,
)
from .._domain import WorkflowFunctionError, _validate_function_id


@dataclass(frozen=True)
class FunctionRelease:
    version: str
    download_url: str
    sha256: str
    catalog_name: str


@dataclass(frozen=True)
class FunctionInfo:
    id: str
    name: str
    description: str
    install_allowed: bool
    releases: tuple[FunctionRelease, ...]

    @property
    def current(self) -> FunctionRelease:
        return self.releases[0]

    def select(self, version: str | None) -> FunctionRelease:
        if not self.install_allowed:
            raise PackageCatalogError(
                f"Catalog '{self.current.catalog_name}' is discovery-only. "
                f"Cannot install function package '{self.id}'."
            )
        if version is None:
            return self.current
        requested = _version(version)
        for release in self.releases:
            if Version(release.version) == requested:
                return release
        raise PackageCatalogError(
            f"Function package '{self.id}' version '{version}' not found "
            f"in catalog '{self.current.catalog_name}'."
        )


def _version(value: Any) -> Version:
    if isinstance(value, str):
        try:
            return Version(value)
        except InvalidVersion:
            pass
    raise PackageCatalogError(f"Invalid function catalog version {value!r}.")


class FunctionCatalog(PackageCatalog):
    KIND = "function"
    LABEL = "function packages"
    ENV_VAR = "SPECKIT_FUNCTION_CATALOG_URL"
    DEFAULT_CATALOG_URL = (
        "https://raw.githubusercontent.com/github/spec-kit/main/workflows/function-catalog.json"
    )
    COMMUNITY_CATALOG_URL = (
        "https://raw.githubusercontent.com/github/spec-kit/main/workflows/function-catalog.community.json"
    )

    def _read_config(self, path: Path) -> Any:
        if path.parent.parent != self.project_root:
            return super()._read_config(path)
        try:
            with project_files(self.project_root) as files:
                return yaml.safe_load(files.read_text(path.relative_to(self.project_root)))
        except (ProjectPolicyError, FileHelperError) as exc:
            raise PackageCatalogValidationError(str(exc)) from exc

    def _write_config(self, path: Path, data: dict[str, Any]) -> None:
        try:
            with project_files(self.project_root) as files:
                files.mkdir(".specify", exist_ok=True)
                files.write_text(
                    path.relative_to(self.project_root),
                    yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                )
        except (ProjectPolicyError, FileHelperError) as exc:
            raise PackageCatalogValidationError(str(exc)) from exc

    def _parse_entry(self, fid: str, entry: dict[str, Any]) -> FunctionInfo:
        try:
            _validate_function_id(fid)
        except WorkflowFunctionError as exc:
            raise PackageCatalogError(str(exc)) from exc
        if entry.get("id", fid) != fid:
            raise PackageCatalogError(f"Function '{fid}' has a mismatched catalog ID.")
        catalog = entry["_catalog_name"]
        history = entry.get("releases", {})
        if not isinstance(history, dict):
            raise PackageCatalogError(f"Function '{fid}' has an invalid releases mapping.")

        def release(version: str, record: dict[str, Any]) -> FunctionRelease:
            url = record.get("download_url")
            digest = record.get("sha256")
            if not isinstance(url, str) or not url.strip():
                raise PackageCatalogError(f"Function '{fid}' {version} needs a download_url.")
            self._validate_catalog_url(url)
            if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
                raise PackageCatalogError(f"Function '{fid}' {version} needs a SHA-256 digest.")
            return FunctionRelease(version, url, digest.lower(), catalog)

        current = entry.get("version")
        current_key = _version(current)
        first = release(current, entry)
        releases = {}
        for version, record in history.items():
            key = _version(version)
            if key == current_key or key in releases:
                raise PackageCatalogError(f"Function '{fid}' repeats release version '{version}'.")
            if not isinstance(record, dict) or {
                "version", "id", "releases", "_catalog_name", "_install_allowed"
            }.intersection(record):
                raise PackageCatalogError(f"Function '{fid}' has an invalid release '{version}'.")
            releases[key] = release(version, record)
        return FunctionInfo(
            fid, str(entry.get("name") or fid), str(entry.get("description") or ""),
            entry["_install_allowed"],
            (first, *(releases[k] for k in sorted(releases, reverse=True))),
        )

    def get_function_info(self, function_id: str) -> FunctionInfo:
        _validate_function_id(function_id)
        record = self._get_merged_packages().get(function_id)
        if record is None:
            raise PackageCatalogError(f"Function package '{function_id}' not found in catalogs.")
        return self._parse_entry(function_id, record)

    def search(self, query: str | None = None) -> list[FunctionInfo]:
        needle = (query or "").casefold()
        matches = []
        for fid, record in self._get_merged_packages().items():
            info = self._parse_entry(fid, record)
            if needle in f"{info.id} {info.name} {info.description}".casefold():
                matches.append(info)
        return matches
