"""Generate the community workflow directory and DocFX detail pages from the catalog."""

import argparse
import html
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent.parent


def text(value: object, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} must be a non-empty string")
    return value


def escape_metadata(value: str) -> str:
    # Literal blank lines end raw HTML blocks in DocFX's Markdown parser.
    return html.escape(value).replace("\r", "&#13;").replace("\n", "&#10;")


def url(value: object, context: str) -> str:
    value = text(value, context)
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(character.isspace() or ord(character) < 32 for character in value)
    ):
        raise ValueError(f"{context} must be an HTTPS URL without credentials or whitespace")
    return value


def unique_keys(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate catalog key: {key}")
        result[key] = value
    return result


def integrations(entry: dict) -> list[str]:
    declared = entry.get("requires", {}).get("integrations", {})
    if not isinstance(declared, dict) or set(declared) - {"any"}:
        raise ValueError(f"{entry['id']}.requires.integrations must contain an any list")
    values = declared.get("any", [])
    if not isinstance(values, list):
        raise ValueError(f"{entry['id']}.requires.integrations.any must be a list")
    return [text(value, f"{entry['id']}.requires.integrations.any") for value in values]


def load_workflows(catalog_path: Path) -> list[dict]:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    if not isinstance(catalog, dict) or catalog.get("schema_version") != "1.0":
        raise ValueError("workflow catalog must be an object with schema_version 1.0")
    entries = catalog.get("workflows")
    if not isinstance(entries, dict):
        raise ValueError("workflow catalog must contain a workflows object")
    for workflow_id, entry in entries.items():
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", workflow_id):
            raise ValueError(f"invalid workflow ID: {workflow_id}")
        if not isinstance(entry, dict) or entry.get("id") != workflow_id:
            raise ValueError(f"{workflow_id}: entry ID must match its catalog key")
        for field in ("name", "description", "author", "version"):
            text(entry.get(field), f"{workflow_id}.{field}")
        url(entry.get("url"), f"{workflow_id}.url")
        for field in ("repository", "documentation", "changelog"):
            if field in entry:
                url(entry[field], f"{workflow_id}.{field}")
        requires = entry.get("requires", {})
        if not isinstance(requires, dict):
            raise ValueError(f"{workflow_id}.requires must be an object")
        if "speckit_version" in requires:
            text(requires["speckit_version"], f"{workflow_id}.requires.speckit_version")
        integrations(entry)
        tags = entry.get("tags", [])
        if not isinstance(tags, list):
            raise ValueError(f"{workflow_id}.tags must be a list")
        for tag in tags:
            text(tag, f"{workflow_id}.tags")
        for field in ("license", "created_at", "updated_at"):
            if field in entry:
                text(entry[field], f"{workflow_id}.{field}")
        if "sha256" in entry and (
            not isinstance(entry["sha256"], str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", entry["sha256"])
        ):
            raise ValueError(f"{workflow_id}.sha256 must contain 64 hexadecimal digits")
    return sorted(entries.values(), key=lambda entry: (entry["name"].casefold(), entry["id"]))


def repository_stars(workflows: list[dict]) -> dict[str, int | None]:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "spec-kit-workflow-documentation",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    repositories = {}
    for entry in workflows:
        repository = entry.get("repository")
        if repository is None:
            continue
        parsed = urlsplit(repository)
        path = parsed.path.strip("/").removesuffix(".git")
        if (
            parsed.netloc.lower() != "github.com"
            or parsed.query
            or parsed.fragment
            or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", path)
        ):
            print(f"Warning: stars unavailable for {repository}: not a GitHub repository URL", file=sys.stderr)
            repositories[repository] = None
        else:
            repositories[repository] = path.casefold()

    def fetch(repository: str) -> int | None:
        request = Request(f"https://api.github.com/repos/{repository}", headers=headers)
        try:
            with urlopen(request, timeout=10) as response:
                data = json.load(response)
            count = data.get("stargazers_count") if isinstance(data, dict) else None
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise ValueError("GitHub response has no valid stargazers_count")
            return count
        except (OSError, ValueError, HTTPException) as exc:
            print(f"Warning: stars unavailable for {repository}: {exc}", file=sys.stderr)
            return None

    unique = sorted({repository for repository in repositories.values() if repository is not None})
    with ThreadPoolExecutor(max_workers=6) as pool:
        counts = dict(zip(unique, pool.map(fetch, unique)))
    return {
        repository: counts.get(key) if key is not None else None
        for repository, key in repositories.items()
    }


def star_badge(entry: dict, count: int | None) -> str:
    if count is None:
        return '<span class="workflow-stars">Stars unavailable</span>'
    repository = entry["repository"].rstrip("/").removesuffix(".git")
    return (
        f'<a class="workflow-stars" href="{html.escape(repository)}/stargazers" '
        f'aria-label="{count:,} GitHub repository stars" '
        f'title="Repository stars at the last documentation build">'
        f'<span aria-hidden="true">&#9734;</span> {count:,}</a>'
    )


def directory(workflows: list[dict], stars: dict[str, int | None]) -> str:
    escape = escape_metadata
    tags = sorted(
        {tag for entry in workflows for tag in entry.get("tags", [])},
        key=lambda tag: (tag.casefold(), tag),
    )
    declared = sorted(
        {name for entry in workflows for name in integrations(entry)},
        key=lambda name: (name.casefold(), name),
    )
    options = "".join(f'<option value="{escape(tag)}">{escape(tag)}</option>' for tag in tags)
    integration_options = "".join(f'<option value="{escape(name)}">{escape(name)}</option>' for name in declared)
    rows = []
    for entry in workflows:
        names = integrations(entry)
        requirement = "Any of: " + ", ".join(names) if names else "No integrations declared"
        search = " ".join(
            [entry[field] for field in ("id", "name", "description", "author")]
            + entry.get("tags", []) + names
        )
        badges = "".join(f'<span class="workflow-tag">{escape(tag)}</span>' for tag in entry.get("tags", []))
        rows.append(
            f'<li class="workflow-entry" data-workflow-search="{escape(search)}" '
            f'data-workflow-integrations="{escape(json.dumps(names))}" '
            f'data-workflow-tags="{escape(json.dumps(entry.get("tags", [])))}">'
            f'<div class="workflow-entry-heading"><h2><a href="workflows/{entry["id"]}.md">'
            f'{escape(entry["name"])}</a></h2><div class="workflow-entry-stats"><span class="workflow-version">'
            f'{escape(entry["version"])}</span>{star_badge(entry, stars.get(entry.get("repository")))}</div></div>'
            f'<p>{escape(entry["description"])}</p>'
            f'<p class="workflow-entry-meta">By {escape(entry["author"])}'
            f' <span aria-hidden="true">&middot;</span> {escape(requirement)}</p>'
            f'<div class="workflow-tags" aria-label="Tags">{badges}</div></li>'
        )
    return f"""<!-- Generated by docs/generate_workflows.py; do not edit. -->
<link rel="stylesheet" href="../assets/workflow-catalog.css">
<script src="../assets/workflow-catalog.js" defer></script>
<div class="workflow-catalog" data-workflow-catalog>
<form class="workflow-controls" data-workflow-controls hidden role="search" aria-label="Find community workflows">
<div class="workflow-search"><label for="workflow-query">Search workflows</label>
<input id="workflow-query" name="q" type="search" placeholder="Name, purpose, author, or integration" autocomplete="off"></div>
<div><label for="workflow-integration">Declared integration</label><select id="workflow-integration" name="integration">
<option value="">All declared integrations</option>{integration_options}</select></div>
<div><label for="workflow-tag">Tag</label><select id="workflow-tag" name="tag">
<option value="">All tags</option>{options}</select></div>
<div><label for="workflow-sort">Sort</label><select id="workflow-sort" name="sort">
<option value="az">Name: A to Z</option><option value="za">Name: Z to A</option></select></div>
<button type="reset" class="workflow-reset">Clear filters</button>
</form>
<p class="workflow-result-count" data-workflow-status role="status" aria-live="polite" aria-atomic="true">{len(workflows)} workflows</p>
<p data-workflow-empty hidden>No workflows match these filters. Try another search or clear the filters.</p>
<ul class="workflow-results">{"".join(rows)}</ul>
</div>
"""


def detail(entry: dict, stars: int | None) -> str:
    escape = escape_metadata
    names = integrations(entry)
    metadata = {
        "Workflow ID": entry["id"],
        "Catalog version": entry["version"],
        "Author": entry["author"],
        "Repository stars": f"{stars:,}" if stars is not None else "Unavailable",
        "License": entry.get("license", "Not provided"),
        "Requires Spec Kit": entry.get("requires", {}).get("speckit_version", "Not specified"),
        "Declared integrations": "Any of: " + ", ".join(names) if names else "Not specified",
        "Tags": ", ".join(entry.get("tags", [])) or "None listed",
        "Created": entry.get("created_at", "Not provided"),
        "Updated": entry.get("updated_at", "Not provided"),
    }
    definitions = "".join(
        f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>" for label, value in metadata.items()
    )
    links = " ".join(
        f'<a href="{escape(entry[field])}">{label}</a>'
        for field, label in (
            ("repository", "View source and README"),
            ("documentation", "Author documentation"),
            ("changelog", "Changelog"),
        )
        if field in entry
    ) or "No source repository or documentation links listed; inspect the release before installation."
    checksum = (
        "<p>Before installation, compute the downloaded artifact's SHA-256 and "
        "compare it with the catalog SHA-256 below. If they do not match, "
        "stop and do not install the artifact.</p>"
        f'<p>Catalog SHA-256: <code>{escape(entry["sha256"])}</code></p>'
        if entry.get("sha256") else
        "<p>No SHA-256 digest is listed in this catalog entry. Obtain and verify "
        "an integrity digest from a source you trust before installation.</p>"
    )
    return f"""<!-- Generated by docs/generate_workflows.py; do not edit. -->
<link rel="stylesheet" href="../../assets/workflow-catalog.css">

<div class="workflow-detail">
<p><a href="../workflows.md">Back to community workflows</a></p>
<h1>{escape(entry["name"])}</h1>
<p>{escape(entry["description"])}</p>
<p class="workflow-source-links">{links}</p>
<h2>Workflow details</h2>
<dl class="workflow-metadata">{definitions}</dl>
<p>Requirements are author-declared expectations, not enforced permissions or
a sandbox. Missing integration metadata does not imply support for every integration.
Repository stars reflect the last documentation build, not a safety assessment.</p>
<h2>Review before installing or running</h2>
<p>This workflow is independently maintained. Maintainers check catalog metadata only;
they do not review, audit, endorse, or support workflow code, scripts, or dependencies.
You must vet the exact release, required integrations, custom steps, shell commands
and environment values, side effects, credentials, and review gates before installation and use.</p>
<p>The community catalog is discovery-only. A listing does not make
<code>specify workflow add {escape(entry["id"])}</code> installable through that source.
Inspect active workflow and step catalogs; project configuration may select sources
you did not choose. Use only separately vetted, install-allowed catalogs or an explicit
release source after review.</p>
<p>After vetting, download and inspect the <a href="{escape(entry["url"])}">catalog-listed
artifact for version {escape(entry["version"])}</a>. It may be raw YAML or a complete
package; raw YAML does not include adjacent scripts or resources.</p>
{checksum}
<p>A digest checks artifact integrity; it is not evidence of code review or safety.
Direct-URL installation selects the source explicitly and does not use catalog digest
verification. Verify the downloaded bytes before installing a local definition or package;
see the <a href="../../workflows/cli.md#install-a-workflow">workflow installation options</a>.</p>
<p>Installing a workflow does not run it. Running a workflow executes its steps;
it is not a dry run. Test unfamiliar workflows in a disposable project and review
applicable gate, rejection, failure, and resume behavior.</p>
<h2>See also</h2>
<ul><li><a href="../../workflows/catalogs.md">Workflow catalogs and source trust</a></li>
<li><a href="../../workflow-steps/types.md#reviewing-shell-execution">Review shell execution</a></li>
<li><a href="../../workflows/publishing.md">Publish a community workflow</a></li></ul>
</div>
"""


def generate(catalog_path: Path, docs_path: Path, *, fetch_stars: bool = False) -> int:
    workflows = load_workflows(catalog_path)
    stars = repository_stars(workflows) if fetch_stars else {}
    pages = {f"{entry['id']}.md": detail(entry, stars.get(entry.get("repository"))) for entry in workflows}
    listing = directory(workflows, stars)
    details_path = docs_path / "community" / "workflows"
    details_path.mkdir(parents=True, exist_ok=True)
    for stale in details_path.glob("*.md"):
        if stale.name not in pages:
            stale.unlink()
    for name, content in pages.items():
        (details_path / name).write_text(content, encoding="utf-8")
    include_path = docs_path / "_generated"
    include_path.mkdir(parents=True, exist_ok=True)
    (include_path / "workflow-directory.md").write_text(listing, encoding="utf-8")
    return len(workflows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=ROOT / "workflows/catalog.community.json")
    parser.add_argument("--docs", type=Path, default=ROOT / "docs")
    parser.add_argument("--fetch-stars", action="store_true", help="Fetch GitHub repository star counts at build time")
    args = parser.parse_args()
    try:
        count = generate(args.catalog, args.docs, fetch_stars=args.fetch_stars)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Workflow documentation generation failed: {exc}\n")
    print(f"Generated directory and detail pages for {count} community workflows.")


if __name__ == "__main__":
    main()
