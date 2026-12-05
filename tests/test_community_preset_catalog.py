"""Published community-preset entries track the submitted release metadata."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "presets" / "catalog.community.json"

RELEASE = {
    "version": "0.2.9",
    "download_url": (
        "https://github.com/hindermath/spec-kit-preset-model-routing-governance/"
        "archive/refs/tags/v0.2.9.zip"
    ),
    "documentation": (
        "https://github.com/hindermath/spec-kit-preset-model-routing-governance/"
        "blob/v0.2.9/README.md"
    ),
    "sha256": "c604067ece8e3473db442151f1e466da4475899aeaa65f20f4bd83164852ef11",
    "tags": [
        "model-routing",
        "agents",
        "governance",
        "provider-neutral",
        "spec-kit",
    ],
}


def test_model_routing_governance_catalog_tracks_v029_release():
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    entry = catalog["presets"]["model-routing-governance"]

    for key, value in RELEASE.items():
        assert entry[key] == value

    assert entry["provides"] == {"templates": 4, "commands": 2}
    assert entry["created_at"] == "2026-08-10T00:00:00Z"
    assert entry["updated_at"] == catalog["updated_at"]
