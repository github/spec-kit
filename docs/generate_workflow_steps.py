"""Generate the community executable step-package directory from its catalog."""

import argparse
import json
import re
from pathlib import Path

if __package__:
    from . import generate_workflows as shared
else:
    import generate_workflows as shared


ROOT = Path(__file__).resolve().parent.parent
escape = shared.escape_metadata


def package_files(entry: dict) -> dict[str, str]:
    step_url = entry.get("step_yml_url", entry.get("url"))
    shared.url(step_url, f"{entry['id']}.step_yml_url")
    init_url = entry.get("init_url")
    if init_url is None:
        if not step_url.endswith("step.yml"):
            raise ValueError(f"{entry['id']}: cannot derive __init__.py URL")
        init_url = step_url[:-len("step.yml")] + "__init__.py"
    shared.url(init_url, f"{entry['id']}.init_url")
    extras = entry.get("extra_files", {})
    if not isinstance(extras, dict):
        raise ValueError(f"{entry['id']}.extra_files must be an object")
    files = {"step.yml": step_url, "__init__.py": init_url}
    seen = {("step.yml",), ("__init__.py",)}
    for name, value in extras.items():
        parts = name.split("/")
        if (
            not re.fullmatch(r"[A-Za-z0-9._~/-]+", name)
            or any(part in ("", ".", "..") for part in parts)
            or any(part.casefold() in {".git", "__pycache__", ".ds_store"} for part in parts)
        ):
            raise ValueError(f"{entry['id']}: invalid package file path: {name}")
        folded = tuple(part.casefold() for part in parts)
        if any(folded[:len(other)] == other or other[:len(folded)] == folded for other in seen):
            raise ValueError(f"{entry['id']}: conflicting package file path: {name}")
        seen.add(folded)
        files[name] = shared.url(value, f"{entry['id']}.extra_files.{name}")
    return files


def load_steps(catalog_path: Path) -> list[dict]:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"), object_pairs_hook=shared.unique_keys)
    if not isinstance(catalog, dict) or catalog.get("schema_version") != "1.0":
        raise ValueError("step catalog must be an object with schema_version 1.0")
    entries = catalog.get("steps")
    if not isinstance(entries, dict):
        raise ValueError("step catalog must contain a steps object")
    for step_id, entry in entries.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", step_id):
            raise ValueError(f"invalid step ID: {step_id}")
        if not isinstance(entry, dict) or entry.get("id") != step_id:
            raise ValueError(f"{step_id}: entry ID must match its catalog key")
        for field in ("name", "description", "author", "version"):
            shared.text(entry.get(field), f"{step_id}.{field}")
        for field in ("repository", "documentation", "changelog", "download_url"):
            if field in entry:
                shared.url(entry[field], f"{step_id}.{field}")
        requires = entry.get("requires", {})
        if not isinstance(requires, dict):
            raise ValueError(f"{step_id}.requires must be an object")
        if "speckit_version" in requires:
            shared.text(requires["speckit_version"], f"{step_id}.requires.speckit_version")
        tags = entry.get("tags", [])
        if not isinstance(tags, list):
            raise ValueError(f"{step_id}.tags must be a list")
        for tag in tags:
            shared.text(tag, f"{step_id}.tags")
        for field in ("license", "created_at", "updated_at"):
            if field in entry:
                shared.text(entry[field], f"{step_id}.{field}")
        files = package_files(entry)
        if "sha256" in entry:
            hashes = entry["sha256"]
            if (
                not isinstance(hashes, dict) or hashes.keys() != files.keys()
                or any(not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", value)
                       for value in hashes.values())
            ):
                raise ValueError(f"{step_id}.sha256 must pin exactly every package file with 64 hex digits")
    return sorted(entries.values(), key=lambda entry: (entry["name"].casefold(), entry["name"], entry["id"]))


def directory(steps: list[dict], stars: dict[str, int | None]) -> str:
    tags = sorted({tag for entry in steps for tag in entry.get("tags", [])},
                  key=lambda tag: (tag.casefold(), tag))
    options = "".join(f'<option value="{escape(tag)}">{escape(tag)}</option>' for tag in tags)
    rows = []
    for entry in steps:
        search = " ".join([entry[field] for field in ("id", "name", "description", "author")]
                          + entry.get("tags", []))
        badges = "".join(f'<span class="workflow-tag">{escape(tag)}</span>' for tag in entry.get("tags", []))
        rows.append(
            f'<li class="workflow-entry" data-step-search="{escape(search)}" '
            f'data-step-tags="{escape(json.dumps(entry.get("tags", [])))}">'
            f'<div class="workflow-entry-heading"><h2><a href="workflow-steps/{entry["id"]}.md">'
            f'{escape(entry["name"])}</a></h2><div class="workflow-entry-stats">'
            f'<span class="workflow-version">{escape(entry["version"])}</span>'
            f'{shared.star_badge(entry, stars.get(entry.get("repository")))}</div></div>'
            f'<p>{escape(entry["description"])}</p>'
            f'<p class="workflow-entry-meta">Type: <code>{escape(entry["id"])}</code>'
            f' <span aria-hidden="true">&middot;</span> By {escape(entry["author"])}</p>'
            f'<div class="workflow-tags" aria-label="Tags">{badges}</div></li>'
        )
    return f"""<!-- Generated by docs/generate_workflow_steps.py; do not edit. -->
<link rel="stylesheet" href="../assets/workflow-catalog.css">
<script src="../assets/workflow-step-catalog.js" defer></script>
<div class="workflow-catalog" data-step-catalog>
<form class="workflow-controls" data-step-controls hidden role="search" aria-label="Find community workflow step types">
<div class="workflow-search"><label for="step-query">Search step types</label>
<input id="step-query" name="q" type="search" placeholder="Name, type, purpose, or author" autocomplete="off"></div>
<div><label for="step-tag">Tag</label><select id="step-tag" name="tag">
<option value="">All tags</option>{options}</select></div>
<div><label for="step-sort">Sort</label><select id="step-sort" name="sort">
<option value="az">Name: A to Z</option><option value="za">Name: Z to A</option></select></div>
<button type="reset" class="workflow-reset">Clear filters</button>
</form>
<p class="workflow-result-count" data-step-status role="status" aria-live="polite" aria-atomic="true">{len(steps)} step types</p>
<p data-step-empty hidden>No step types match these filters. Try another search or clear the filters.</p>
<ul class="workflow-results">{"".join(rows)}</ul>
</div>
"""


def detail(entry: dict, stars: int | None) -> str:
    metadata = {
        "Step type": entry["id"],
        "Catalog version": entry["version"],
        "Package author": entry["author"],
        "Repository stars": f"{stars:,}" if stars is not None else "Unavailable",
        "License": entry.get("license", "Not provided"),
        "Declared Spec Kit compatibility": entry.get("requires", {}).get("speckit_version", "Not specified"),
        "Tags": ", ".join(entry.get("tags", [])) or "None listed",
        "Created": entry.get("created_at", "Not provided"),
        "Updated": entry.get("updated_at", "Not provided"),
    }
    definitions = "".join(f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>"
                          for label, value in metadata.items())
    links = " ".join(
        f'<a href="{escape(entry[field])}">{label}</a>' if field in entry else f"<span>{label}: Not provided</span>"
        for field, label in (("repository", "Source repository"), ("documentation", "Author documentation"),
                             ("changelog", "Changelog"))
    )
    hashes = entry.get("sha256", {})
    files = "".join(
        f'<li><a href="{escape(value)}"><code>{escape(name)}</code></a>: '
        + (f'SHA-256 <code>{hashes[name]}</code>' if name in hashes else "SHA-256 not provided")
        + "</li>"
        for name, value in package_files(entry).items()
    )
    archive = (
        f'<p><a href="{escape(entry["download_url"])}">Catalog-listed archive for version '
        f'{escape(entry["version"])}</a>. The catalog does not provide an archive digest.</p>'
        if "download_url" in entry else
        "<p>No release archive URL or archive digest is provided in this catalog entry. "
        "The individual file links below are not an installable archive.</p>"
    )
    checksum = (
        "<p>The SHA-256 values below cover individual catalog-downloaded files, not the archive. "
        "An install-allowed catalog verifies these digests before installation; "
        "a mismatch stops installation. They do not authenticate archive contents.</p>"
        if hashes else
        "<p>No per-file SHA-256 digests are listed. Obtain and verify integrity digests from "
        "a source you trust before installation. Legacy unqualified catalog installs can "
        "omit digests; exact-version catalog installs require complete per-file digests.</p>"
    )
    return f"""<!-- Generated by docs/generate_workflow_steps.py; do not edit. -->
<link rel="stylesheet" href="../../assets/workflow-catalog.css">

<div class="workflow-detail">
<p><a href="../workflow-steps.md">Back to community workflow step types</a></p>
<h1>{escape(entry["name"])}</h1>
<p>{escape(entry["description"])}</p>
<p class="workflow-source-links">{links}</p>
<h2>Step package details</h2>
<dl class="workflow-metadata">{definitions}</dl>
<p>Compatibility is author-declared advisory metadata, not enforced by the current
step installer. Missing metadata does not imply compatibility. The CLI does not
resolve or install custom step dependencies. Review the release documentation for
runtime and tool requirements, credentials, network access, outputs, failure behavior,
and side effects; these are not fully represented in the catalog.
Repository stars reflect the last documentation build, not a safety assessment.</p>
<h2>Review before installing or loading</h2>
<p>This is an executable Python step package, not a workflow definition.
Maintainers validate submission metadata and package shape; they do not review,
audit, endorse, or support submitted Python code. You must vet the exact release,
all package files and dependencies, and their side effects before installation and use.</p>
<p>The built-in community catalog is discovery-only:
<code>specify workflow step add {escape(entry["id"])}</code> cannot install from
that source. Inspect <code>specify workflow step catalog list</code> and project
configuration; active sources may have been selected by someone else. Use only a
separately vetted, install-allowed catalog or an explicitly reviewed archive or local package.</p>
{archive}
<p>Direct <code>--from</code> installation asks for trust confirmation before any
network request, but does not accept or verify an archive digest. Before installation,
download the archive and compute its SHA-256; compare it with a publisher-provided
digest from a source you trust where available. If no archive digest is available,
obtain one from a trusted source; the per-file mapping is not a substitute.
If digests differ, stop and do not install. To install the exact bytes you checked,
inspect and unpack the verified archive and use <code>--dev</code> on its complete
local package directory. A later <code>--from</code> command downloads again.
A digest establishes integrity, not code safety.</p>
{checksum}
<h2>Catalog package files</h2>
<ul>{files}</ul>
<p>Installation validates and copies the package without importing its Python.
Later <code>specify workflow add</code>, <code>update</code>, <code>run</code>, and <code>resume</code>
load installed step packages and execute import-time Python with your privileges,
even before checking for workflow updates or executing a particular custom step. This is not a sandbox.
Test unfamiliar packages in a disposable project and remove packages you no longer trust.</p>
<h2>See also</h2>
<ul><li><a href="../../workflow-steps/cli.md#step-management">Step installation options</a></li>
<li><a href="../../workflow-steps/catalogs.md">Step catalogs, releases, and source trust</a></li>
<li><a href="../../workflow-steps/developing.md">Package contract and runtime behavior</a></li>
<li><a href="../../workflow-steps/publishing.md">Publish a community step type</a></li></ul>
</div>
"""


def generate(catalog_path: Path, docs_path: Path, *, fetch_stars: bool = False) -> int:
    steps = load_steps(catalog_path)
    stars = shared.repository_stars(steps) if fetch_stars else {}
    pages = {f"{entry['id']}.md": detail(entry, stars.get(entry.get("repository"))) for entry in steps}
    listing = directory(steps, stars)
    details_path = docs_path / "community" / "workflow-steps"
    details_path.mkdir(parents=True, exist_ok=True)
    for stale in details_path.glob("*.md"):
        if stale.name not in pages:
            stale.unlink()
    for name, content in pages.items():
        (details_path / name).write_text(content, encoding="utf-8")
    include_path = docs_path / "_generated"
    include_path.mkdir(parents=True, exist_ok=True)
    (include_path / "workflow-step-directory.md").write_text(listing, encoding="utf-8")
    return len(steps)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=ROOT / "workflows/step-catalog.community.json")
    parser.add_argument("--docs", type=Path, default=ROOT / "docs")
    parser.add_argument("--fetch-stars", action="store_true", help="Fetch GitHub repository stars at build time")
    args = parser.parse_args()
    try:
        count = generate(args.catalog, args.docs, fetch_stars=args.fetch_stars)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Workflow step documentation generation failed: {exc}\n")
    print(f"Generated directory and detail pages for {count} community workflow step types.")


if __name__ == "__main__":
    main()
