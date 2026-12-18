"""Documentation and fixture checks for post-delivery persistence models."""

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
PERSISTING_SPECS = REPO_ROOT / "docs" / "how-to" / "persisting-specs.md"


def write_feature(directory: Path) -> dict[str, Path]:
    directory.mkdir(parents=True)
    paths = {
        "spec": directory / "spec.md",
        "plan": directory / "plan.md",
        "tasks": directory / "tasks.md",
    }
    paths["spec"].write_text(
        "# 001-backup\n\n## Requirements\n\n- FR-001: Retry once.\n",
        encoding="utf-8",
    )
    paths["plan"].write_text(
        "# Plan\n\nUse the synchronous retry helper.\n",
        encoding="utf-8",
    )
    paths["tasks"].write_text(
        "# Tasks\n\n- [x] T001: Add retry helper.\n",
        encoding="utf-8",
    )
    return paths


def apply_flow_back(paths: dict[str, Path]) -> None:
    paths["spec"].write_text(
        paths["spec"].read_text(encoding="utf-8")
        + "\n## Revision\n\nFR-001 now retries twice.\n",
        encoding="utf-8",
    )
    paths["plan"].write_text(
        paths["plan"].read_text(encoding="utf-8")
        + "\n## Revision\n\nUse two bounded retry attempts.\n",
        encoding="utf-8",
    )
    paths["tasks"].write_text(
        paths["tasks"].read_text(encoding="utf-8")
        + "\n- [ ] T002: Verify the second retry attempt.\n",
        encoding="utf-8",
    )


def apply_flow_forward(specs_root: Path) -> dict[str, Path]:
    original = write_feature(specs_root / "001-backup")
    original_spec = original["spec"].read_text(encoding="utf-8")
    original_plan = original["plan"].read_text(encoding="utf-8")
    original_tasks = original["tasks"].read_text(encoding="utf-8")

    follow_up = write_feature(specs_root / "002-backup-alert")
    follow_up["spec"].write_text(
        "# 002-backup-alert\n\n"
        "## Requirements\n\n"
        "- FR-001: Notify the operator after retry exhaustion.\n\n"
        "## Related requirements\n\n"
        "- [001-backup FR-001](../001-backup/spec.md)\n",
        encoding="utf-8",
    )
    follow_up["plan"].write_text(
        "# Plan\n\nSend an alert after retry exhaustion.\n",
        encoding="utf-8",
    )
    follow_up["tasks"].write_text(
        "# Tasks\n\n- [ ] T001: Add operator alert.\n",
        encoding="utf-8",
    )

    assert original["spec"].read_text(encoding="utf-8") == original_spec
    assert original["plan"].read_text(encoding="utf-8") == original_plan
    assert original["tasks"].read_text(encoding="utf-8") == original_tasks
    return follow_up


def apply_living_spec(paths: dict[str, Path]) -> None:
    paths["spec"].write_text(
        "# 001-backup\n\n## Requirements\n\n"
        "- FR-001: Retry once, then notify the operator.\n",
        encoding="utf-8",
    )
    paths["plan"].write_text(
        "# Plan\n\nImplement retry and operator notification.\n",
        encoding="utf-8",
    )
    paths["tasks"].write_text(
        "# Tasks\n\n"
        "- [ ] T001: Implement retry and notification behavior.\n",
        encoding="utf-8",
    )


def test_persistence_guide_compares_three_models():
    report = PERSISTING_SPECS.read_text(encoding="utf-8")

    for heading in (
        "## Flow-Back Spec",
        "## Flow-Forward Spec",
        "## Living Spec",
    ):
        assert heading in report

    comparison = report.split("### Advantages, trade-offs, and suitable use cases", 1)[1]
    for model in ("Flow-back", "Flow-forward", "Living spec"):
        assert f"| {model}" in comparison

    assert "| Advantages | Trade-offs | Suitable use cases |" in comparison


def test_persistence_guide_preserves_shared_delivery_boundary():
    report = PERSISTING_SPECS.read_text(encoding="utf-8")

    assert "The model is a team convention, not a CLI setting." in report
    assert "changing models does not change the delivery sequence" in report


def test_flow_back_updates_original_artifacts(tmp_path):
    paths = write_feature(tmp_path / "001-backup")

    apply_flow_back(paths)

    assert "FR-001 now retries twice." in paths["spec"].read_text(encoding="utf-8")
    assert "Use two bounded retry attempts." in paths["plan"].read_text(
        encoding="utf-8"
    )
    assert "T002: Verify the second retry attempt." in paths["tasks"].read_text(
        encoding="utf-8"
    )


def test_flow_forward_preserves_original_and_creates_linked_follow_up(tmp_path):
    specs_root = tmp_path / "specs"

    follow_up = apply_flow_forward(specs_root)
    original = specs_root / "001-backup"

    assert (original / "spec.md").read_text(encoding="utf-8") == (
        "# 001-backup\n\n## Requirements\n\n- FR-001: Retry once.\n"
    )
    assert (original / "plan.md").read_text(encoding="utf-8") == (
        "# Plan\n\nUse the synchronous retry helper.\n"
    )
    assert (original / "tasks.md").read_text(encoding="utf-8") == (
        "# Tasks\n\n- [x] T001: Add retry helper.\n"
    )

    follow_up_spec = follow_up["spec"].read_text(encoding="utf-8")
    assert "## Related requirements" in follow_up_spec
    assert "[001-backup FR-001](../001-backup/spec.md)" in follow_up_spec
    assert "Notify the operator after retry exhaustion." in follow_up_spec
    assert "- [ ] T001: Add operator alert." in follow_up["tasks"].read_text(
        encoding="utf-8"
    )


def test_living_spec_updates_primary_specification(tmp_path):
    paths = write_feature(tmp_path / "001-backup")

    apply_living_spec(paths)

    primary_spec = paths["spec"].read_text(encoding="utf-8")
    assert "Retry once, then notify the operator." in primary_spec
    assert "FR-001: Retry once.\n" not in primary_spec
    assert paths["plan"].read_text(encoding="utf-8") == (
        "# Plan\n\nImplement retry and operator notification.\n"
    )
    assert paths["tasks"].read_text(encoding="utf-8") == (
        "# Tasks\n\n- [ ] T001: Implement retry and notification behavior.\n"
    )
