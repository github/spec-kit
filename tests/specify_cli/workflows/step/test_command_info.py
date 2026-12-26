"""Command-focused workflow tests."""

from typing import ClassVar

import pytest


class TestWorkflowStepRichMarkup:
    """Step discovery commands render metadata as literal text."""

    METADATA: ClassVar[dict[str, str]] = {
        "id": "[magenta]step-id[/magenta]",
        "name": "[red]Step Name[/red]",
        "version": "[green]1.0.0[/green]",
        "author": "[yellow]Author[/yellow]",
        "description": "[blue]Description[/blue]",
    }

    def test_info_escapes_catalog_metadata(
        self, project_dir, monkeypatch
    ):
        from typer.testing import CliRunner

        from specify_cli import app
        from specify_cli.workflows.step.catalog import StepCatalog, StepRegistry

        metadata = dict(self.METADATA)
        monkeypatch.chdir(project_dir)
        monkeypatch.setattr(StepRegistry, "get", lambda _registry, step_id: None)
        monkeypatch.setattr(
            StepCatalog,
            "get_step_info",
            lambda _catalog, step_id: metadata,
        )

        result = CliRunner().invoke(
            app, ["workflow", "step", "info", metadata["id"]]
        )

        assert result.exit_code == 0, result.output
        for value in metadata.values():
            assert value in result.output

    def test_info_escapes_missing_step_id(self, project_dir, monkeypatch):
        from typer.testing import CliRunner

        from specify_cli import app
        from specify_cli.workflows.step.catalog import StepCatalog, StepRegistry

        step_id = "[red]missing[/red]"
        monkeypatch.chdir(project_dir)
        monkeypatch.setattr(StepRegistry, "get", lambda _registry, step_id: None)
        monkeypatch.setattr(
            StepCatalog,
            "get_step_info",
            lambda _catalog, step_id: None,
        )

        result = CliRunner().invoke(
            app, ["workflow", "step", "info", step_id]
        )

        assert result.exit_code == 1, result.output
        assert step_id in result.output

    def test_info_prints_local_source(self, project_dir, monkeypatch):
        from typer.testing import CliRunner

        from specify_cli import app
        from specify_cli.workflows.step.catalog import StepRegistry

        monkeypatch.chdir(project_dir)
        monkeypatch.setattr(
            StepRegistry,
            "get",
            lambda _registry, step_id: {
                "name": "Local Step",
                "version": "1.0.0",
                "source": "local",
            },
        )

        result = CliRunner().invoke(app, ["workflow", "step", "info", "local-step"])

        assert result.exit_code == 0, result.output
        assert "Source:" in result.output
        assert "local" in result.output

    def test_info_prints_catalog_source_with_name(self, project_dir, monkeypatch):
        from typer.testing import CliRunner

        from specify_cli import app
        from specify_cli.workflows.step.catalog import StepRegistry

        monkeypatch.chdir(project_dir)
        monkeypatch.setattr(
            StepRegistry,
            "get",
            lambda _registry, step_id: {
                "name": "Catalog Step",
                "version": "1.0.0",
                "source": "catalog",
                "catalog_name": "default",
            },
        )

        result = CliRunner().invoke(app, ["workflow", "step", "info", "catalog-step"])

        assert result.exit_code == 0, result.output
        assert "catalog (default)" in result.output


def test_info_versions_shows_current_and_history_from_discovery_catalog(
    project_dir, monkeypatch
):
    from typer.testing import CliRunner

    from specify_cli import app
    from specify_cli.workflows.step.catalog import StepCatalog

    monkeypatch.chdir(project_dir)
    monkeypatch.setattr(
        StepCatalog, "_get_merged_steps",
        lambda self: {
            "deploy": {
                "id": "deploy", "name": "Deploy", "version": "2.0",
                "_install_allowed": False,
                "releases": {
                    "1.0": {
                        "url": "https://example.com/1.0/step.yml",
                        "sha256": {
                            "step.yml": "0" * 64,
                            "__init__.py": "1" * 64,
                        },
                    },
                },
            }
        },
    )
    result = CliRunner().invoke(
        app, ["workflow", "step", "info", "deploy", "--versions"]
    )
    assert result.exit_code == 0, result.output
    assert "2.0 (current)" in result.output
    assert "1.0" in result.output
    assert "discovery only; not installable" in result.output


@pytest.mark.parametrize("install_allowed", [True, False], ids=["installable", "discovery-only"])
def test_info_respects_catalog_install_policy(project_dir, monkeypatch, install_allowed):
    from typer.testing import CliRunner

    from specify_cli import app
    from specify_cli.workflows.step.catalog import StepCatalog

    (project_dir / ".specify" / "step-catalogs.yml").write_text(
        "catalogs:\n"
        "  - name: custom\n"
        "    url: https://example.com/step-catalog.json\n"
        "    priority: 1\n"
        f"    install_allowed: {'true' if install_allowed else 'false'}\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SPECKIT_STEP_CATALOG_URL", raising=False)
    monkeypatch.chdir(project_dir)
    monkeypatch.setattr(
        StepCatalog,
        "_fetch_single_catalog",
        lambda self, entry, force_refresh=False: {
            "steps": {
                "decision": {
                    "id": "decision",
                    "name": "Decision",
                    "version": "0.9.0",
                    "author": "Community Author",
                    "description": "Typed bounded choice step.",
                }
            }
        },
    )

    result = CliRunner().invoke(app, ["workflow", "step", "info", "decision"])

    assert result.exit_code == 0, result.output
    normalized = " ".join(result.output.split())
    assert "Not installed" in normalized
    if install_allowed:
        assert "Install with: specify workflow step add decision" in normalized
        assert "Discovery only" not in normalized
    else:
        assert "Install with:" not in normalized
        assert "specify workflow step add" not in normalized
        assert "Discovery only; catalog installation is disabled." in normalized


def test_info_follows_winning_discovery_only_catalog_over_lower_installable_source(
    project_dir, monkeypatch
):
    from typer.testing import CliRunner

    from specify_cli import app
    from specify_cli.workflows.step.catalog import StepCatalog

    (project_dir / ".specify" / "step-catalogs.yml").write_text(
        "catalogs:\n"
        "  - name: community\n"
        "    url: https://community.example/step-catalog.json\n"
        "    priority: 1\n"
        "    install_allowed: false\n"
        "  - name: team\n"
        "    url: https://team.example/step-catalog.json\n"
        "    priority: 2\n"
        "    install_allowed: true\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SPECKIT_STEP_CATALOG_URL", raising=False)
    monkeypatch.chdir(project_dir)

    def _fake_fetch(self, entry, force_refresh=False):
        return {
            "steps": {
                "decision": {
                    "id": "decision",
                    "name": f"Decision ({entry.name})",
                    "version": "0.9.0",
                    "_install_allowed": True,
                }
            }
        }

    monkeypatch.setattr(StepCatalog, "_fetch_single_catalog", _fake_fetch)

    runner = CliRunner()
    info_result = runner.invoke(app, ["workflow", "step", "info", "decision"])
    assert info_result.exit_code == 0, info_result.output
    normalized = " ".join(info_result.output.split())
    assert "Decision (community)" in normalized
    assert "Not installed" in normalized
    assert "Install with:" not in normalized
    assert "specify workflow step add" not in normalized
    assert "Discovery only; catalog installation is disabled." in normalized

    add_result = runner.invoke(app, ["workflow", "step", "add", "decision"])
    assert add_result.exit_code == 1, add_result.output
    assert "discovery-only catalog" in " ".join(add_result.output.split())
