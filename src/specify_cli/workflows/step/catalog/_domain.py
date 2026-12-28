"""Step catalog discovery, installation, and registry domain API."""

from __future__ import annotations

import json as json
import os as os
from pathlib import Path
from typing import Any

from ..._package_catalog import (
    PackageCatalog,
    PackageCatalogEntry as StepCatalogEntry,
    PackageCatalogError as StepCatalogError,
    PackageCatalogValidationError as StepValidationError,
)
from ..._package_registry import PackageRegistry

__all__ = ["StepCatalog", "StepCatalogEntry", "StepCatalogError", "StepRegistry", "StepValidationError"]


class StepRegistry(PackageRegistry):
    """Manages the registry of installed custom step types.

    Tracks installed step types and their metadata in
    ``.specify/workflows/steps/step-registry.json``. Persistence and record
    mutation are shared with function packages in
    :class:`~specify_cli.workflows._package_registry.PackageRegistry`.
    """

    REGISTRY_FILE = "step-registry.json"
    RECORDS_KEY = "steps"
    DIRECTORY = "steps"
    LABEL = "step"
    ERROR = StepValidationError

    @property
    def steps_dir(self) -> Path:
        return self.base_dir


# ---------------------------------------------------------------------------
# StepCatalog
# ---------------------------------------------------------------------------


class StepCatalog(PackageCatalog):
    """Manages step catalog fetching, caching, and searching.

    Resolution order for catalog sources:
    1. ``SPECKIT_STEP_CATALOG_URL`` env var (overrides all)
    2. Project-level ``.specify/step-catalogs.yml``
    3. User-level ``~/.specify/step-catalogs.yml``
    4. Built-in defaults (official + community)
    """

    DEFAULT_CATALOG_URL = (
        "https://raw.githubusercontent.com/github/spec-kit/main/"
        "workflows/step-catalog.json"
    )
    COMMUNITY_CATALOG_URL = (
        "https://raw.githubusercontent.com/github/spec-kit/main/"
        "workflows/step-catalog.community.json"
    )
    KIND = "step"
    # Legacy step add tolerates unusable priorities in existing sources.
    VALIDATE_CONFIG_ON_ADD = False
    LABEL = "step types"
    ENV_VAR = "SPECKIT_STEP_CATALOG_URL"

    def __init__(self, project_root: Path) -> None:
        super().__init__(project_root)
        self.steps_dir = self.cache_dir.parent

    def _max_json_catalog_bytes(self) -> int:
        from . import MAX_JSON_CATALOG_BYTES

        return MAX_JSON_CATALOG_BYTES

    def _get_merged_steps(self, force_refresh: bool = False) -> dict[str, dict[str, Any]]:
        return self._get_merged_packages(force_refresh)

    # -- Public API -------------------------------------------------------

    def search(
        self,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search step types across all configured catalogs."""
        from ._versions import available_versions

        merged = self._get_merged_steps()
        results: list[dict[str, Any]] = []

        for step_id, step_data in merged.items():
            available_versions(step_data, step_id)
            step_data.setdefault("id", step_id)
            if query:
                q = query.lower()
                searchable = " ".join(
                    [
                        str(step_data.get("name") or ""),
                        str(step_data.get("description") or ""),
                        str(step_data.get("id") or ""),
                    ]
                ).lower()
                if q not in searchable:
                    continue
            results.append(step_data)
        return results

    def get_step_info(
        self, step_id: str, version: str | None = None
    ) -> dict[str, Any] | None:
        """Get the current or an exact release from the winning catalog."""
        from ._versions import select_release

        merged = self._get_merged_steps()
        step = merged.get(step_id)
        if step:
            step.setdefault("id", step_id)
            return select_release(step, step_id, version)
        return None
