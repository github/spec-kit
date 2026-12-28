"""Configuration shared by workflow step and function catalogs."""

from pathlib import Path

import pytest
import yaml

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
