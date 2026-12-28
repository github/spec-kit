"""Shared source selection, configuration, caching and priority for workflow packages."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .._download_security import MAX_JSON_CATALOG_BYTES, read_response_limited
from .._file_policy import ProjectPolicyError, project_files
from ..file_helper import FileHelper, FileHelperError
from ._catalog_cache import read_cache_json, write_cache_json

logger = logging.getLogger(__name__)


class PackageCatalogError(Exception):
    """Base error for package catalog operations."""


class PackageCatalogValidationError(PackageCatalogError):
    """Validation error for package catalog config or package data."""


class _CatalogConfigLoader(yaml.SafeLoader):
    """Reject YAML merges during composition, before mappings are expanded."""

    def compose_node(self, parent, index):
        node = super().compose_node(parent, index)
        if node.tag == "tag:yaml.org,2002:merge":
            raise yaml.YAMLError("YAML merge keys are not supported in catalog configuration.")
        return node


class _CatalogFetchError(PackageCatalogError):
    """A download failure eligible for stale-cache fallback during discovery."""


class _DuplicateCatalogField(PackageCatalogError):
    """An ambiguous JSON object in a package catalog."""


def _unique_json_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateCatalogField(f"Duplicate field '{key}' in package catalog.")
        result[key] = value
    return result


# ---------------------------------------------------------------------------
# PackageCatalogEntry
# ---------------------------------------------------------------------------


@dataclass
class PackageCatalogEntry:
    """Represents a single package catalog source in the catalog stack."""

    url: str
    name: str
    priority: int
    install_allowed: bool
    description: str = ""


class PackageCatalog:
    """Package kinds supply their own source names, storage and release format."""

    KIND: str
    LABEL: str
    ENV_VAR: str
    DEFAULT_CATALOG_URL: str
    COMMUNITY_CATALOG_URL: str
    CACHE_DURATION = 3600
    VALIDATE_CONFIG_ON_ADD = True
    # Step discovery historically skips malformed responses from a source.
    STRICT_PAYLOAD = False

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self.config_name = f"{self.KIND}-catalogs.yml"
        self.cache_dir = project_root / ".specify" / "workflows" / f"{self.KIND}s" / ".cache"

    def _max_json_catalog_bytes(self) -> int:
        return MAX_JSON_CATALOG_BYTES

    # -- Catalog resolution -----------------------------------------------

    def _validate_catalog_url(self, url: str) -> None:
        """Validate that a catalog URL uses HTTPS, including local hosts."""
        from urllib.parse import urlparse

        # A malformed authority (e.g. an unterminated IPv6 bracket
        # "https://[::1") makes urlparse / hostname access raise ValueError.
        # This validator's contract is to raise PackageCatalogValidationError for a bad
        # URL, so surface that rather than leaking a raw ValueError past the
        # command handler (which only catches PackageCatalogValidationError). Mirrors
        # specify_cli.catalogs (#3435).
        try:
            parsed = urlparse(url)
            hostname = parsed.hostname
            _ = parsed.port
        except (TypeError, ValueError):
            raise PackageCatalogValidationError(
                f"Catalog URL is malformed: {url}"
            ) from None
        if parsed.scheme != "https":
            # A scheme-less value (``example.com/catalog.json``) would otherwise read
            # "got ://". The value itself is not echoed: callers render errors as Rich markup.
            got = f"{parsed.scheme}://" if parsed.scheme else "a URL with no scheme"
            raise PackageCatalogValidationError(
                f"Catalog URL must use HTTPS (got {got})."
            )
        if not hostname:
            raise PackageCatalogValidationError(
                "Catalog URL must be a valid URL with a host."
            )

    def _read_config(self, path: Path) -> Any:
        try:
            if path == self.project_root / ".specify" / self.config_name:
                with project_files(self.project_root) as files:
                    relative = path.relative_to(self.project_root)
                    try:
                        text = files.read_text(relative)
                    except FileNotFoundError:
                        # An allowed but dangling link must not select a lower layer.
                        if files.allow_symlinks:
                            with FileHelper(self.project_root) as no_links:
                                no_links.stat(relative)
                        raise
            else:
                home = Path.home()
                with FileHelper(home) as files:
                    text = files.read_text(path.relative_to(home))
            return yaml.load(text, Loader=_CatalogConfigLoader)
        except RecursionError as exc:
            raise PackageCatalogValidationError("Catalog configuration is nested too deeply.") from exc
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

    def _parse_install_allowed(self, value: Any, index: int) -> bool:
        """Preserve the original step catalog coercion rules."""
        if isinstance(value, str):
            return value.strip().lower() in ("true", "yes", "1")
        return bool(value)

    def _load_catalog_config(
        self, config_path: Path
    ) -> list[PackageCatalogEntry] | None:
        """Load catalog stack configuration from a YAML file."""
        try:
            data = self._read_config(config_path)
        except FileNotFoundError:
            return None
        except (yaml.YAMLError, OSError, UnicodeError) as exc:
            raise PackageCatalogValidationError(
                f"Failed to read catalog config {config_path}: {exc}"
            ) from exc
        indexed_entries = self._parse_catalog_config(data, config_path)
        if indexed_entries is None:
            return None
        return [entry for _, entry in indexed_entries]

    @staticmethod
    def _validate_source_fields(item: Any, index: int) -> None:
        # Formatting a collection can expand a small YAML alias graph many
        # times. Check types before coercion and keep values out of errors.
        if not isinstance(item, dict):
            raise PackageCatalogValidationError(
                f"Invalid catalog entry at index {index}: "
                f"expected a mapping, got {type(item).__name__}"
            )
        for field in ("url", "name", "description"):
            if field in item and not isinstance(item[field], str):
                raise PackageCatalogValidationError(
                    f"Invalid {field} for catalog at index {index}: expected a string."
                )
        if "priority" in item:
            priority = item["priority"]
            if isinstance(priority, bool) or not isinstance(priority, (str, int, float)):
                raise PackageCatalogValidationError(
                    f"Invalid priority for catalog at index {index}: expected integer."
                )

    def _parse_catalog_config(
        self, data: Any, config_path: Path, *, validate_urls: bool = True
    ) -> list[tuple[int, PackageCatalogEntry]] | None:
        """Validate and order sources, retaining their original YAML positions."""
        # Validate shape before emptiness so malformed, falsy configuration
        # cannot silently select a lower-priority layer.
        if data is None:
            return None
        if not isinstance(data, dict):
            raise PackageCatalogValidationError(
                f"Invalid catalog config: expected a mapping, "
                f"got {type(data).__name__}"
            )
        catalogs_data = data.get("catalogs")
        if catalogs_data is None:
            return None
        if not isinstance(catalogs_data, list):
            raise PackageCatalogValidationError(
                f"Invalid catalog config: 'catalogs' must be a list, "
                f"got {type(catalogs_data).__name__}"
            )
        if not catalogs_data:
            return None

        entries: list[tuple[int, PackageCatalogEntry]] = []
        for idx, item in enumerate(catalogs_data):
            self._validate_source_fields(item, idx)
            install_allowed = self._parse_install_allowed(item.get("install_allowed", False), idx)
            url = item.get("url", "").strip()
            if not url:
                continue
            if validate_urls:
                self._validate_catalog_url(url)
            try:
                priority = int(item.get("priority", idx + 1))
            except (TypeError, ValueError, OverflowError):
                raise PackageCatalogValidationError(
                    f"Invalid priority for catalog at index {idx}: expected integer."
                ) from None
            entries.append(
                (
                    idx,
                    PackageCatalogEntry(
                        url=url,
                        name=item.get("name", f"catalog-{idx + 1}"),
                        priority=priority,
                        install_allowed=install_allowed,
                        description=item.get("description", ""),
                    ),
                )
            )
        entries.sort(key=lambda item: item[1].priority)
        if not entries:
            raise PackageCatalogValidationError(
                f"Catalog config {config_path} contains {len(catalogs_data)} "
                f"entries but none have valid URLs."
            )
        return entries

    def get_active_catalogs(self) -> list[PackageCatalogEntry]:
        """Get the ordered list of active package catalogs."""
        # 1. Environment variable override
        env_url = os.environ.get(self.ENV_VAR, "").strip()
        if env_url:
            self._validate_catalog_url(env_url)
            return [
                PackageCatalogEntry(
                    url=env_url,
                    name="env-override",
                    priority=1,
                    install_allowed=True,
                    description=f"From {self.ENV_VAR}",
                )
            ]

        # 2. Project-level config
        project_config = self.project_root / ".specify" / self.config_name
        project_entries = self._load_catalog_config(project_config)
        if project_entries is not None:
            return project_entries

        # 3. User-level config
        home = Path.home()
        user_config = home / ".specify" / self.config_name
        user_entries = self._load_catalog_config(user_config)
        if user_entries is not None:
            return user_entries

        # 4. Built-in defaults
        return [
            PackageCatalogEntry(
                url=self.DEFAULT_CATALOG_URL,
                name="default",
                priority=1,
                install_allowed=True,
                description=f"Official {self.LABEL}",
            ),
            PackageCatalogEntry(
                url=self.COMMUNITY_CATALOG_URL,
                name="community",
                priority=2,
                install_allowed=False,
                description=f"Community-contributed {self.LABEL} (discovery only)",
            ),
        ]

    # -- Caching ----------------------------------------------------------

    def _get_cache_paths(self, url: str) -> tuple[Path, Path]:
        """Get cache file paths for a URL (hash-based)."""
        url_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
        cache_file = self.cache_dir / f"{self.KIND}-catalog-{url_hash}.json"
        meta_file = self.cache_dir / f"{self.KIND}-catalog-{url_hash}-meta.json"
        return cache_file, meta_file

    def _is_url_cache_valid(self, url: str) -> bool:
        """Check if cached data for a URL is still fresh."""
        _, meta_file = self._get_cache_paths(url)
        try:
            meta = read_cache_json(self.project_root, meta_file)
            if not isinstance(meta, dict):
                return False
            fetched_at = float(meta.get("fetched_at", 0))
            return (time.time() - fetched_at) < self.CACHE_DURATION
        except (UnicodeError, json.JSONDecodeError, OSError, TypeError, ValueError):
            return False

    def _fetch_single_catalog(
        self, entry: PackageCatalogEntry, force_refresh: bool = False
    ) -> dict[str, Any]:
        """Fetch a single catalog, using cache when possible."""
        cache_file, meta_file = self._get_cache_paths(entry.url)

        if not force_refresh and self._is_url_cache_valid(entry.url):
            try:
                cached = read_cache_json(
                    self.project_root, cache_file, object_pairs_hook=_unique_json_fields,
                )
                if isinstance(cached, dict):
                    return cached
            except _DuplicateCatalogField:
                raise
            except (UnicodeDecodeError, json.JSONDecodeError, OSError):
                # Ignore invalid/unreadable cache and fall back to fetching from source.
                pass

        try:
            data = self._download_catalog(entry)
        except _CatalogFetchError:
            try:
                cached = read_cache_json(
                    self.project_root, cache_file, object_pairs_hook=_unique_json_fields,
                )
                if isinstance(cached, dict):
                    return cached
            except _DuplicateCatalogField:
                raise
            except (UnicodeError, json.JSONDecodeError, ValueError, OSError):
                # Stale-cache read failed; let the original fetch error propagate.
                pass
            raise

        try:
            write_cache_json(self.project_root, cache_file, data, indent=2)
            write_cache_json(
                self.project_root, meta_file,
                {"url": entry.url, "fetched_at": time.time()},
            )
        except OSError as exc:
            logger.warning("Could not safely cache %s catalog %s: %s", self.KIND, entry.url, exc)

        return data

    def _download_catalog(self, entry: PackageCatalogEntry) -> dict[str, Any]:
        """Fetch from the configured HTTPS source without consulting project caches."""
        from urllib.parse import urlparse

        from specify_cli.authentication.http import URLPolicyError, open_url as _open_url

        def _validate_url(url: str) -> None:
            # A malformed authority (e.g. "https://[::1") makes urlparse /
            # hostname access raise ValueError; treat it as a refused fetch
            # rather than leaking a raw ValueError (this also validates the
            # post-redirect resp.geturl(), so a hostile redirect target cannot
            # crash the fetch either).
            try:
                parsed = urlparse(url)
                hostname = parsed.hostname
                _ = parsed.port
            except (TypeError, ValueError):
                raise URLPolicyError(
                    f"Refusing to fetch catalog from malformed URL: {url}"
                ) from None
            if parsed.scheme != "https":
                raise URLPolicyError(
                    f"Refusing to fetch catalog from non-HTTPS URL: {url}"
                )
            if not hostname:
                raise URLPolicyError(
                    f"Refusing to fetch catalog from URL with no hostname: {url}"
                )

        # Validate EVERY redirect hop, not just the final URL: _open_url follows
        # redirects, so an https:// entry that 30x-redirects through http:// (or
        # to a non-HTTPS host mid-chain) could otherwise let a network attacker
        # rewrite the next hop and slip a payload past a final-URL-only check.
        # redirect_validator runs before each hop; the geturl() check below is
        # retained as a defense-in-depth backstop. Mirrors the presets/extensions
        # catalog fix (#3523 / #3524).
        def _validate_redirect(_old_url: str, new_url: str) -> None:
            _validate_url(new_url)

        try:
            _validate_url(entry.url)
            with _open_url(
                entry.url, timeout=30, redirect_validator=_validate_redirect
            ) as resp:
                _validate_url(resp.geturl())
                payload = read_response_limited(
                    resp,
                    max_bytes=self._max_json_catalog_bytes(),
                    error_type=PackageCatalogError,
                    label=f"{self.KIND} catalog",
                )
        except URLPolicyError as exc:
            raise PackageCatalogError(
                f"Failed to fetch catalog from {entry.url}: {exc.reason}"
            ) from exc
        except Exception as exc:
            raise _CatalogFetchError(
                f"Failed to fetch catalog from {entry.url}: {exc}"
            ) from exc

        try:
            data = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_json_fields)
        except (ValueError, RecursionError) as exc:
            # A broken function source cannot be replaced by stale data or a
            # lower-priority source. Preserve the legacy step fallback.
            error = PackageCatalogValidationError if self.STRICT_PAYLOAD else _CatalogFetchError
            raise error(f"Failed to fetch catalog from {entry.url}: {exc}") from exc
        if not isinstance(data, dict):
            raise PackageCatalogValidationError(
                f"Catalog from {entry.url} is not a valid JSON object."
            )

        return data

    def _get_merged_packages(
        self, force_refresh: bool = False
    ) -> dict[str, dict[str, Any]]:
        """Merge packages from all active catalogs (lower priority number wins)."""
        catalogs = self.get_active_catalogs()
        merged: dict[str, dict[str, Any]] = {}
        fetch_errors = 0

        for entry in reversed(catalogs):
            try:
                data = self._fetch_single_catalog(entry, force_refresh)
            except _DuplicateCatalogField:
                raise
            except PackageCatalogError as exc:
                if self.STRICT_PAYLOAD and isinstance(exc, PackageCatalogValidationError):
                    raise
                fetch_errors += 1
                continue
            merged.update(self._source_packages(data, entry))
        if fetch_errors == len(catalogs) and catalogs:
            raise PackageCatalogError(f"All configured {self.KIND} catalogs failed to fetch.")
        return merged

    def _iter_records(
        self, data: dict[str, Any], entry: PackageCatalogEntry
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        """Retain the permissive step reader for legacy catalogs."""
        packages = data.get(f"{self.KIND}s")
        if isinstance(packages, dict):
            for package_id, record in packages.items():
                if isinstance(record, dict):
                    yield package_id, record
        elif isinstance(packages, list):
            for record in packages:
                if not isinstance(record, dict) or record.get("id") is None:
                    continue
                package_id = str(record["id"]).strip()
                if package_id:
                    yield package_id, {**record, "id": package_id}

    def _source_packages(
        self, data: dict[str, Any], entry: PackageCatalogEntry
    ) -> dict[str, dict[str, Any]]:
        """Attach policy from the configured source, never from its payload."""
        result: dict[str, dict[str, Any]] = {}
        for package_id, record in self._iter_records(data, entry):
            if package_id in result:
                raise PackageCatalogError(
                    f"Duplicate {self.KIND} ID '{package_id}' in catalog '{entry.name}'."
                )
            result[package_id] = {
                **record, "_catalog_name": entry.name, "_install_allowed": entry.install_allowed,
            }
        return result

    def get_catalog_configs(self) -> list[dict[str, Any]]:
        """Return current catalog configuration as a list of dicts."""
        entries = self.get_active_catalogs()
        return [
            {
                "name": e.name,
                "url": e.url,
                "priority": e.priority,
                "install_allowed": e.install_allowed,
                "description": e.description,
            }
            for e in entries
        ]

    def add_catalog(self, url: str, name: str | None = None) -> str:
        """Add a catalog source to the project-level config."""
        url = url.strip()
        self._validate_catalog_url(url)
        config_path = self.project_root / ".specify" / self.config_name
        normalized_name = name.strip() if name is not None else ""

        data: dict[str, Any] = {"catalogs": []}
        try:
            raw = self._read_config(config_path)
        except FileNotFoundError:
            raw = None
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            raise PackageCatalogValidationError(
                f"Catalog config file is unreadable or malformed: {exc}"
            ) from exc
        if raw is not None:
            if not isinstance(raw, dict):
                raise PackageCatalogValidationError(
                    "Catalog config file is corrupted (expected a mapping)."
                )
            data = raw

        catalogs = data.get("catalogs", [])
        if not isinstance(catalogs, list):
            raise PackageCatalogValidationError(
                "Catalog config 'catalogs' must be a list."
            )
        for idx, cat in enumerate(catalogs):
            self._validate_source_fields(cat, idx)
            if cat.get("url", "").strip() == url:
                generated_name = f"catalog-{idx + 1}"
                existing_name = (cat.get("name") or generated_name).strip()
                if not normalized_name or existing_name == normalized_name:
                    self._parse_catalog_config(data, config_path)
                    return "unchanged"
                raise PackageCatalogValidationError(
                    f"Catalog URL already configured: {url}"
                )

        # Coerce existing priorities to int with a safe fallback so a user-edited
        # catalog configuration with a non-integer priority (e.g. "1") doesn't blow up.
        def _coerce_priority(value: Any) -> int:
            try:
                return int(value)
            except (TypeError, ValueError, OverflowError):
                # OverflowError: int(float("inf")) — treat an uncoercible
                # existing priority as 0 rather than crashing 'catalog add'.
                return 0

        max_priority = max(
            (
                _coerce_priority(cat.get("priority", idx + 1))
                for idx, cat in enumerate(catalogs)
            ),
            default=0,
        )
        catalogs.append(
            {
                "name": normalized_name or f"catalog-{len(catalogs) + 1}",
                "url": url,
                "priority": max_priority + 1,
                "install_allowed": True,
                "description": "",
            }
        )
        data["catalogs"] = catalogs
        if self.VALIDATE_CONFIG_ON_ADD:
            # Validate the exact project stack being saved, even when an
            # environment override selects a different stack for discovery.
            self._parse_catalog_config(data, config_path)

        try:
            self._write_config(config_path, data)
        except OSError as exc:
            raise PackageCatalogValidationError(
                f"Failed to write catalog config {config_path}: {exc}"
            ) from exc
        return "added"

    def remove_catalog(self, index: int) -> str:
        """Remove a project source by its index in the active catalog list."""
        if os.environ.get(self.ENV_VAR, "").strip():
            raise PackageCatalogValidationError(
                f"The active catalog comes from {self.ENV_VAR}. "
                "Unset that variable to remove a project catalog source."
            )
        config_path = self.project_root / ".specify" / self.config_name
        try:
            data = self._read_config(config_path)
        except FileNotFoundError:
            raise PackageCatalogValidationError(
                f"No {self.KIND} catalog config file found."
            ) from None
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            raise PackageCatalogValidationError(
                f"Catalog config file is unreadable or malformed: {exc}"
            ) from exc
        entries = self._parse_catalog_config(
            data, config_path, validate_urls=False
        ) or []

        if index < 0 or index >= len(entries):
            raise PackageCatalogValidationError(
                f"Catalog index {index} out of range (0-{len(entries) - 1})."
            )

        source_index, entry = entries[index]
        data["catalogs"].pop(source_index)

        try:
            self._write_config(config_path, data)
        except OSError as exc:
            raise PackageCatalogValidationError(
                f"Failed to write catalog config {config_path}: {exc}"
            ) from exc

        return entry.name
