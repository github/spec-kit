"""Workflow function release selection and validation."""

import pytest

from specify_cli.workflows._package_catalog import PackageCatalogError
from specify_cli.workflows.function.catalog import FunctionCatalog


@pytest.fixture
def record(catalog_server):
    entry, _, _ = catalog_server
    return dict(entry, _catalog_name="team", _install_allowed=True)


@pytest.mark.parametrize("patch, message", [
    ({"sha256": "bad"}, "SHA-256"),
    ({"id": "other"}, "mismatched"),
    ({"download_url": "http://localhost/p.zip"}, "HTTPS"),
    ({"releases": {"2.0": {}}}, "repeats"),
    ({"releases": {"1.0": {"_install_allowed": True}}}, "invalid release"),
    ({"releases": {"1.0": {"download_url": "https://example.test/a"}}}, "SHA-256"),
])
def test_rejects_invalid_release(project_dir, record, patch, message):
    with pytest.raises(PackageCatalogError, match=message):
        FunctionCatalog(project_dir)._parse_entry("text", {**record, **patch})


def test_select_release(project_dir, record):
    info = FunctionCatalog(project_dir)._parse_entry("text", record)
    assert info.select(None) == info.current
    assert info.select("1.0").sha256 == record["releases"]["1.0.0"]["sha256"]
    with pytest.raises(PackageCatalogError, match="not found"):
        info.select("3.0")
    with pytest.raises(PackageCatalogError, match="Invalid"):
        info.select("bad")
    record["_install_allowed"] = False
    with pytest.raises(PackageCatalogError, match="discovery-only"):
        FunctionCatalog(project_dir)._parse_entry("text", record).select("1.0")


def test_unavailable_pin_cannot_fall_through(catalog_server, project_dir, monkeypatch):
    entry, calls, responses = catalog_server
    monkeypatch.delenv("SPECKIT_FUNCTION_CATALOG_URL")
    (project_dir / ".specify/function-catalogs.yml").write_text("""catalogs:
  - {name: preferred, url: https://first.test, install_allowed: true}
  - {name: other, url: https://example.test/functions.json, install_allowed: true}
""")
    responses["https://first.test"] = {"functions": {"text": dict(entry, releases={})}}
    with pytest.raises(PackageCatalogError, match="preferred"):
        FunctionCatalog(project_dir).resolve_install("text", "1.0.0")
    assert calls == ["https://first.test"]


@pytest.mark.parametrize("payload", [
    [], None, "not an object", b"{", {}, {"functions": None}, {"functions": "invalid"}, {"functions": {"text": None}},
    {"functions": [None]}, {"functions": [{}]}, {"functions": [{"id": 2}]},
    {"functions": {"other": {"id": "text"}}},
])
def test_malformed_preferred_source_blocks_lower_copy(project_dir, catalog_server, monkeypatch, payload):
    _, calls, responses = catalog_server
    monkeypatch.delenv("SPECKIT_FUNCTION_CATALOG_URL")
    (project_dir / ".specify/function-catalogs.yml").write_text("""catalogs:
  - {name: preferred, url: https://first.test, install_allowed: false}
  - {name: other, url: https://example.test/functions.json, install_allowed: true}
""")
    responses["https://first.test"] = payload
    catalog = FunctionCatalog(project_dir)
    with pytest.raises(PackageCatalogError):
        catalog.get_function_info("text")
    with pytest.raises(PackageCatalogError):
        catalog.search("text")
    calls.clear()
    with pytest.raises(PackageCatalogError):
        catalog.resolve_install("text", None)
    assert calls == ["https://first.test"]


@pytest.mark.parametrize("available", [True, False])
def test_lower_source_requires_verified_absence(project_dir, catalog_server, monkeypatch, available):
    entry, calls, responses = catalog_server
    monkeypatch.delenv("SPECKIT_FUNCTION_CATALOG_URL")
    (project_dir / ".specify/function-catalogs.yml").write_text("""catalogs:
  - {name: preferred, url: https://first.test, install_allowed: false}
  - {name: other, url: https://example.test/functions.json, install_allowed: true}
""")
    catalog = FunctionCatalog(project_dir)
    if available:
        responses["https://first.test"] = {"functions": {}}
        release = catalog.resolve_install("text", None)
        assert release.catalog_name == "other" and release.sha256 == entry["sha256"]
        assert calls == ["https://first.test", "https://example.test/functions.json"]
    else:
        def offline(validate):
            raise OSError("offline")

        responses["https://first.test"] = offline
        with pytest.raises(PackageCatalogError, match="offline"):
            catalog.resolve_install("text", None)
        assert calls == ["https://first.test"]


@pytest.mark.parametrize("invalid", [b"{", b"\xff", b"null", b"[]"])
def test_invalid_response_does_not_reuse_stale_discovery(project_dir, catalog_server, invalid):
    _, calls, responses = catalog_server
    catalog = FunctionCatalog(project_dir)
    source, = catalog.get_active_catalogs()
    assert catalog.get_function_info("text").install_allowed
    responses[source.url] = invalid
    with pytest.raises(PackageCatalogError):
        catalog._get_merged_packages(force_refresh=True)
    assert calls == [source.url, source.url]
