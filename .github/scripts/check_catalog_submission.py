"""Check a proposed catalog record against its published manifest."""

import argparse
import json
from pathlib import Path
from pathlib import PurePosixPath
from runpy import run_path
import sys
import tomllib
import zipfile

REPOSITORY = Path(__file__).resolve().parents[2]
MANIFESTS = {
    "bundles": "bundle.yml",
    "extensions": "extension.yml",
    "integrations": "integration.yml",
    "presets": "preset.yml",
    "steps": "step.yml",
    "workflows": "workflow.yml",
}
MAX_MANIFEST_BYTES = 1024 * 1024


def requirement(data: object) -> str:
    if not isinstance(data, dict) or not isinstance(data.get("requires"), dict):
        raise ValueError("Entry or manifest has no requires mapping")
    version = data["requires"].get("speckit_version")
    if not isinstance(version, str):
        raise ValueError("Entry or manifest is missing requires.speckit_version")
    return version


def manifest_bytes(path: Path, name: str, entry_id: str) -> bytes:
    if path.suffix != ".zip":
        with path.open("rb") as manifest:
            return manifest.read(MAX_MANIFEST_BYTES + 1)
    with zipfile.ZipFile(path) as archive:
        candidates = [
            item for item in archive.infolist()
            if not item.is_dir() and PurePosixPath(item.filename).name == name
        ]
        if len(candidates) > 1:
            candidates = [
                item for item in candidates
                if PurePosixPath(item.filename).parent.name == entry_id
            ]
        if len(candidates) != 1:
            raise ValueError(f"Expected one {name} for {entry_id} in the release ZIP")
        with archive.open(candidates[0]) as manifest:
            return manifest.read(MAX_MANIFEST_BYTES + 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path, help="Proposed catalog JSON file")
    parser.add_argument("family", choices=tuple(MANIFESTS))
    parser.add_argument("entry_id")
    parser.add_argument("manifest", type=Path, help="Published manifest or its release ZIP")
    options = parser.parse_args()

    try:
        import yaml

        catalog = json.loads(options.catalog.read_text(encoding="utf-8"))
        if not isinstance(catalog, dict) or not isinstance(catalog.get(options.family), dict):
            raise ValueError(f"Catalog has no {options.family} mapping")
        entry = catalog[options.family].get(options.entry_id)
        published_bytes = manifest_bytes(options.manifest, MANIFESTS[options.family], options.entry_id)
        if len(published_bytes) > MAX_MANIFEST_BYTES:
            raise ValueError("The published manifest exceeds 1 MiB")
        manifest = yaml.safe_load(published_bytes)
        cli_version = tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        module = run_path(str(REPOSITORY / "src/specify_cli/_catalog_compatibility.py"))
        validate_catalog_submission = module["validate_catalog_submission"]
        validate_catalog_submission(requirement(entry), requirement(manifest), cli_version)
    except ImportError as error:
        print(f"Catalog compatibility check blocked: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"Catalog compatibility check blocked: {error}", file=sys.stderr)
        return 2
    except (ValueError, RuntimeError, zipfile.BadZipFile, yaml.YAMLError) as error:
        print(f"Catalog submission rejected: {error}", file=sys.stderr)
        return 1
    print(f"Catalog compatibility verified for {options.entry_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
