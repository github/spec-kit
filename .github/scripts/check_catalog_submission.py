"""Check a proposed catalog record against its published manifest."""

import argparse
import json
from pathlib import Path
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

# The standalone submission workflow has no installed CLI dependencies.
security = run_path(str(REPOSITORY / "src/specify_cli/_download_security.py"))
open_zip_bounded = security["open_zip_bounded"]
normalize_zip_member_name = security["normalize_zip_member_name"]


def requirement(data: object) -> str:
    if not isinstance(data, dict) or not isinstance(data.get("requires"), dict):
        raise ValueError("Entry or manifest has no requires mapping")
    version = data["requires"].get("speckit_version")
    if not isinstance(version, str):
        raise ValueError("Entry or manifest is missing requires.speckit_version")
    return version


def manifest_bytes(path: Path, name: str) -> bytes:
    if path.suffix.lower() != ".zip":
        with path.open("rb") as manifest:
            return manifest.read(MAX_MANIFEST_BYTES + 1)
    with open_zip_bounded(path) as archive:
        # Match the package root used at installation. A nested example
        # must never override the manifest at the root of the release.
        members = [(normalize_zip_member_name(item.filename), item) for item in archive.infolist()]
        candidates = [item for path_name, item in members if path_name == name]
        if not candidates and name != "bundle.yml":
            # The extension installer permits loose files beside a single
            # wrapper directory. Other installers require a sole wrapper.
            roots = {
                path_name.partition("/")[0] for path_name, _ in members
                if name != "extension.yml" or "/" in path_name
            }
            if len(roots) == 1:
                wrapper = roots.pop()
                if wrapper not in {"", ".", ".."}:
                    candidates = [item for path_name, item in members if path_name == f"{wrapper}/{name}"]
        if len(candidates) != 1:
            raise ValueError(f"Expected one {name} at the package root in the release ZIP")
        with archive.open(candidates[0]) as manifest:
            return manifest.read(MAX_MANIFEST_BYTES + 1)


def published_manifest(path: Path, family: str, entry_id: str) -> object:
    import yaml

    if family == "presets" and path.suffix.lower() == ".zip":
        # Preset archives can contain several packs in arbitrarily named
        # directories. The existing verifier selects by the declared ID.
        import validate_community_preset as verifier

        try:
            manifest, _ = verifier.published_manifest(path, entry_id)
        except verifier.SubmissionMismatch as error:
            raise ValueError(str(error)) from error
        except verifier.Blocked as error:
            raise OSError(str(error)) from error
        return manifest

    data = manifest_bytes(path, MANIFESTS[family])
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("The published manifest exceeds 1 MiB")
    return yaml.safe_load(data)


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
        manifest = published_manifest(options.manifest, options.family, options.entry_id)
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
