from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A minimal Spec Kit project layout: .specify/ plus one feature."""
    root = tmp_path / "proj"
    (root / ".specify").mkdir(parents=True)
    feature = root / "specs" / "001-portal"
    (feature / "contracts").mkdir(parents=True)
    (feature / "checklists").mkdir()
    (feature / "spec.md").write_text("# Spec\n", encoding="utf-8")
    (feature / "plan.md").write_text("# Plan\n", encoding="utf-8")
    (feature / "contracts" / "api.yaml").write_text("openapi: 3.1.0\n", encoding="utf-8")
    (feature / "checklists" / "nfr.md").write_text("- [ ] fast\n", encoding="utf-8")
    return root
