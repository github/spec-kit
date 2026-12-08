from __future__ import annotations

import hashlib
import json
import os

import pytest

from sdlc_orchestrator.ports import AdapterError
from sdlc_orchestrator.speckit import features


def test_lists_features_and_reads_active_feature(project):
    (project / "specs" / "002-reports").mkdir()
    (project / "specs" / ".hidden").mkdir()
    assert features.list_features(project) == ["001-portal", "002-reports"]

    (project / ".specify" / "feature.json").write_text(
        json.dumps({"feature_directory": "specs/002-reports"}), encoding="utf-8")
    assert features.active_feature(project) == "002-reports"


@pytest.mark.parametrize("content", ["not json", json.dumps({"feature_directory": "specs/999-gone"}),
                                     json.dumps(["list"]), json.dumps({"feature_directory": 3})])
def test_active_feature_is_none_when_unusable(project, content):
    (project / ".specify" / "feature.json").write_text(content, encoding="utf-8")
    assert features.active_feature(project) is None


def test_scan_classifies_and_hashes(project):
    refs = {r.path: r for r in features.scan_artifacts(project, "001-portal")}
    assert {p: r.kind for p, r in refs.items()} == {
        "specs/001-portal/checklists/nfr.md": "checklist",
        "specs/001-portal/contracts/api.yaml": "contract",
        "specs/001-portal/plan.md": "plan",
        "specs/001-portal/spec.md": "spec",
    }
    assert refs["specs/001-portal/spec.md"].sha256 == hashlib.sha256(b"# Spec\n").hexdigest()


def test_not_a_project(tmp_path):
    with pytest.raises(AdapterError) as err:
        features.list_features(tmp_path)
    assert err.value.code == "not_a_speckit_project"


@pytest.mark.parametrize("name", ["", "..", "../x", "a/b", "a\\b"])
def test_rejects_unsafe_feature_names(project, name):
    with pytest.raises(AdapterError) as err:
        features.feature_dir(project, name)
    assert err.value.code == "invalid_feature"


def test_missing_feature(project):
    with pytest.raises(AdapterError) as err:
        features.scan_artifacts(project, "404-none")
    assert err.value.code == "feature_not_found"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_scan_ignores_symlinks_out_of_the_project(project, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("do not read", encoding="utf-8")
    (project / "specs" / "001-portal" / "leak.md").symlink_to(secret)
    paths = [r.path for r in features.scan_artifacts(project, "001-portal")]
    assert "specs/001-portal/leak.md" not in paths


def test_oversized_artifact_is_rejected(project, monkeypatch):
    monkeypatch.setattr(features, "MAX_ARTIFACT_BYTES", 4)
    with pytest.raises(AdapterError) as err:
        features.scan_artifacts(project, "001-portal")
    assert err.value.code == "artifact_too_large"
