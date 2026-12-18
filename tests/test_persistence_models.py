"""Documentation checks for post-delivery persistence guidance.

The repository does not implement persistence operations in core, so these
tests verify the documented model comparison and community-extension boundary.
"""

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
PERSISTING_SPECS = REPO_ROOT / "docs" / "how-to" / "persisting-specs.md"


def test_persistence_guide_compares_the_three_issue_models():
    guide = PERSISTING_SPECS.read_text(encoding="utf-8")
    comparison = guide.split(
        "### Comparing the three feature-artifact-retaining models", maxsplit=1
    )[1]

    assert "Constitution-only is a fourth persistence choice" in comparison
    assert "retires those artifacts from the repository" in comparison
    assert "| Model | Advantages | Trade-offs | Suitable use cases |" in comparison
    for model in ("Flow-back", "Flow-forward", "Living spec"):
        assert f"| {model} |" in comparison

    living_spec = comparison.split("| Living spec |", maxsplit=1)[1].splitlines()[0]
    assert "may regenerate" in living_spec
    assert "defining" not in living_spec
    assert "changing models does not change the delivery sequence" in guide
    assert "### Questions for choosing a model" in guide


def test_persistence_guide_evaluates_reconcile_extension_scope():
    guide = PERSISTING_SPECS.read_text(encoding="utf-8")
    evaluation = guide.split("### Existing community extension", maxsplit=1)[1]
    normalized_evaluation = " ".join(evaluation.split())

    assert "https://github.com/stn1slv/spec-kit-reconcile" in normalized_evaluation
    assert "latest release, v1.3.1" in normalized_evaluation
    assert "asks which findings" in normalized_evaluation
    assert "it writes nothing and recommends a new" in normalized_evaluation
    assert (
        "does not automate regeneration"
        in normalized_evaluation
    )
    assert (
        "built-in community catalog is discovery-only" in normalized_evaluation
    )
    assert (
        "does not authorize catalog-based installation or updates"
        in normalized_evaluation
    )
    assert "install-allowed catalog" in normalized_evaluation
