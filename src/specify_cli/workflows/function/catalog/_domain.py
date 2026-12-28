"""Workflow function discovery and digest-pinned archive selection."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from packaging.version import InvalidVersion, Version

from ..._package_catalog import (
    PackageCatalog,
    PackageCatalogEntry,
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
    STRICT_PAYLOAD = True
    LABEL = "function packages"
    ENV_VAR = "SPECKIT_FUNCTION_CATALOG_URL"
    DEFAULT_CATALOG_URL = (
        "https://raw.githubusercontent.com/github/spec-kit/main/workflows/function-catalog.json"
    )
    COMMUNITY_CATALOG_URL = (
        "https://raw.githubusercontent.com/github/spec-kit/main/workflows/function-catalog.community.json"
    )

    def _parse_install_allowed(self, value: Any, index: int) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "yes", "1", "false", "no", "0"):
            return super()._parse_install_allowed(value, index)
        raise PackageCatalogValidationError(
            f"Invalid install_allowed for catalog at index {index}: expected a boolean."
        )

    @staticmethod
    def _validate_record(fid: Any, record: Any) -> None:
        if not isinstance(record, dict):
            raise PackageCatalogError("Expected a mapping for each function record.")
        if not isinstance(fid, str):
            raise PackageCatalogError("Expected a string function ID.")
        try:
            _validate_function_id(fid)
        except WorkflowFunctionError as exc:
            raise PackageCatalogError(str(exc)) from exc
        if record.get("id", fid) != fid:
            raise PackageCatalogError(f"Function '{fid}' has a mismatched catalog ID.")

    def _iter_records(
        self, data: dict[str, Any], entry: PackageCatalogEntry
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        # A malformed preferred source must not expose a less trusted copy.
        functions = data.get("functions")
        if isinstance(functions, dict):
            for fid, record in functions.items():
                self._validate_record(fid, record)
                yield fid, record
        elif isinstance(functions, list):
            for record in functions:
                fid = record.get("id") if isinstance(record, dict) else None
                self._validate_record(fid, record)
                yield fid, record
        else:
            raise PackageCatalogError(f"Invalid functions collection in catalog '{entry.name}'.")

    def resolve_install(self, function_id: str, version: str | None) -> FunctionRelease:
        """Only live sources may authorize installing executable Python."""
        _validate_function_id(function_id)
        for entry in self.get_active_catalogs():
            packages = self._source_packages(self._download_catalog(entry), entry)
            if function_id in packages:
                return self._parse_entry(function_id, packages[function_id]).select(version)
        raise PackageCatalogError(f"Function package '{function_id}' not found in catalogs.")

    def _parse_entry(self, fid: str, entry: dict[str, Any]) -> FunctionInfo:
        self._validate_record(fid, entry)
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
