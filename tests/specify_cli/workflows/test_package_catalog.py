"""Configuration shared by workflow step and function catalogs."""

from pathlib import Path

import pytest
import yaml

from specify_cli.workflows._package_catalog import PackageCatalogValidationError
from specify_cli.workflows.function.catalog import FunctionCatalog
from specify_cli.workflows.step.catalog import StepCatalog


@pytest.fixture(params=[StepCatalog, FunctionCatalog])
def catalog(request, project_dir, monkeypatch):
    monkeypatch.delenv(request.param.ENV_VAR, raising=False)
    return request.param(project_dir)


def test_add_after_implicit_priorities(catalog, project_dir):
    config = project_dir / ".specify" / catalog.config_name
    config.write_text("""catalogs:
  - {url: https://first.test}
  - {url: https://second.test}
""")
    catalog.add_catalog("https://third.test")
    assert [(e.url, e.priority) for e in catalog.get_active_catalogs()] == [
        ("https://first.test", 1), ("https://second.test", 2), ("https://third.test", 3),
    ]


@pytest.mark.parametrize("value, allowed", [
    (True, True), (" YES ", True), ("1", True), ("true", True),
    (False, False), ("no", False), ("0", False), ("false", False),
])
def test_user_catalog_permissions(catalog, tmp_path, monkeypatch, value, allowed):
    home = tmp_path / "home"
    (home / ".specify").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    config = home / ".specify" / catalog.config_name
    config.write_text(yaml.safe_dump({"catalogs": [{"url": "https://team.test", "install_allowed": value}]}))
    assert catalog.get_active_catalogs()[0].install_allowed is allowed


@pytest.mark.parametrize("value, allowed", [
    ([], False), ([False], True), ({}, False), ({"enabled": False}, True),
    (0, False), (2, True), ("unknown", False),
])
def test_legacy_step_permission_coercion(project_dir, value, allowed):
    catalog = StepCatalog(project_dir)
    config = project_dir / ".specify/step-catalogs.yml"
    config.write_text(yaml.safe_dump({"catalogs": [{"url": "https://team.test", "install_allowed": value}]}))
    assert catalog._load_catalog_config(config)[0].install_allowed is allowed


@pytest.mark.parametrize("scope", ["project", "user"])
def test_reject_yaml_merges_before_construction(catalog, project_dir, tmp_path, monkeypatch, scope):
    home = tmp_path / "home"
    (home / ".specify").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    root = project_dir if scope == "project" else home
    config = root / ".specify" / catalog.config_name
    config.write_text("""defaults: &policy {install_allowed: true}
catalogs:
  - url: https://team.test
    <<: *policy
""")

    def unexpected_construction(*args):
        pytest.fail("YAML reached mapping construction before merge rejection")

    monkeypatch.setattr(yaml.SafeLoader, "flatten_mapping", unexpected_construction)
    with pytest.raises(PackageCatalogValidationError, match="merge"):
        catalog.get_active_catalogs()


def test_plain_alias_and_quoted_merge_text_remain_valid(catalog, project_dir):
    config = project_dir / ".specify" / catalog.config_name
    config.write_text("""team: &team https://team.test
catalogs:
  - {url: *team, name: "<<", install_allowed: false}
""")
    source, = catalog.get_active_catalogs()
    assert source.url == "https://team.test" and source.name == "<<"
    assert not source.install_allowed


@pytest.mark.parametrize("payload", [b"null", b"[]", b"{"])
def test_step_discovery_retains_fallback_on_bad_source(project_dir, monkeypatch, payload):
    import io

    monkeypatch.delenv("SPECKIT_STEP_CATALOG_URL", raising=False)
    (project_dir / ".specify/step-catalogs.yml").write_text("""catalogs:
  - {name: preferred, url: https://first.test}
  - {name: other, url: https://other.test}
""")

    def fetch(url, **kwargs):
        response = io.BytesIO(payload if url == "https://first.test" else b'{"steps":{"text":{}}}')
        response.geturl = lambda: url
        return response

    monkeypatch.setattr("specify_cli.authentication.http.open_url", fetch)
    assert StepCatalog(project_dir)._get_merged_steps()["text"]["_catalog_name"] == "other"


@pytest.mark.parametrize("field", ["url", "name", "description", "priority"])
def test_invalid_aliased_source_fields_are_never_rendered(catalog, project_dir, field):
    config = project_dir / ".specify" / catalog.config_name
    # A small, shared collection is enough to check that the error never
    # formats its contents. Scalar aliases remain supported.
    url = "https://team.test"
    fields = {"url": url, field: "*shared"}
    source = "\n    ".join(f"{key}: {value}" for key, value in fields.items())
    config.write_text(f"""values: &values [private-marker]
shared: &shared [*values, *values]
catalogs:
  - {source}
""")
    original = config.read_bytes()
    for operation in (
        catalog.get_active_catalogs,
        lambda: catalog.add_catalog(url, "team"),
        lambda: catalog.add_catalog("https://new.test"),
        lambda: catalog.remove_catalog(0),
    ):
        with pytest.raises(PackageCatalogValidationError, match=field) as error:
            operation()
        assert "private-marker" not in str(error.value)
        assert config.read_bytes() == original


@pytest.mark.parametrize("field, value", [
    ("url", False), ("name", {"key": "value"}), ("description", 42),
])
def test_non_string_user_source_fields_are_rejected(catalog, tmp_path, monkeypatch, field, value):
    home = tmp_path / "home"
    (home / ".specify").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    config = home / ".specify" / catalog.config_name
    config.write_text(yaml.safe_dump({"catalogs": [{"url": "https://team.test", field: value}]}))
    with pytest.raises(PackageCatalogValidationError, match=field):
        catalog.get_active_catalogs()
