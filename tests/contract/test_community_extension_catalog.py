"""Contract coverage for entries in the community extension catalog.

The community catalog is consumed by ``specify extension add`` (via
``ExtensionCatalog``) and by the generated documentation. These tests load the
repository catalog through those real consumers so a missing or malformed
submission entry fails before release.
"""

from __future__ import annotations

import json
from pathlib import Path

from specify_cli.extensions import CatalogEntry, ExtensionCatalog

ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = ROOT / "extensions" / "catalog.community.json"


def _community_payload() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def test_checkwright_is_discoverable_from_the_community_catalog(tmp_path, monkeypatch):
    """A submitted extension must resolve through the same merged-catalog path
    that ``specify extension add`` uses."""
    payload = _community_payload()
    catalog = ExtensionCatalog(tmp_path)
    source = CatalogEntry(
        url=ExtensionCatalog.COMMUNITY_CATALOG_URL,
        name="community",
        priority=1,
        install_allowed=True,
    )
    monkeypatch.setattr(catalog, "get_active_catalogs", lambda: [source])
    monkeypatch.setattr(
        catalog,
        "_fetch_single_catalog",
        lambda entry, force_refresh=False: payload,
    )

    info = catalog.get_extension_info("checkwright")

    assert info is not None
    assert info["id"] == "checkwright"
    assert info["name"] == "Checkwright"
    assert info["version"] == "0.67.0"
    assert info["download_url"] == (
        "https://github.com/checkwright/checkwright/releases/download/"
        "v0.67.0/checkwright-companion-0.67.0.zip"
    )
    assert info["sha256"] == (
        "fb8bda605cfdb2f5ff9937b0023af74ea80c64b823261fb303c094bb9aade68f"
    )
    assert info["requires"] == {
        "speckit_version": ">=1.4.5",
        "tools": [{"name": "git", "required": True}],
    }
    assert info["provides"] == {"commands": 2, "hooks": 1}
    assert info["tags"] == ["quality", "gates", "docs"]


def test_checkwright_entry_generates_community_documentation(tmp_path):
    """The catalog entry must pass the documentation generator's validation."""
    from docs import generate_extensions as generator

    count = generator.generate(CATALOG_PATH, tmp_path)

    assert count == len(_community_payload()["extensions"])
    detail = (tmp_path / "community" / "extensions" / "checkwright.md").read_text(
        encoding="utf-8"
    )
    assert "Checkwright" in detail
    assert "0.67.0" in detail
    assert "2 commands, 1 hook" in detail
