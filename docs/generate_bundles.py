"""Generate the community bundle directory and DocFX detail pages from the catalog."""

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
COMPONENTS = ("extensions", "presets", "steps", "workflows")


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


def load_bundles(catalog_path: Path) -> list[dict]:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    if not isinstance(catalog, dict) or catalog.get("schema_version") != "1.0":
        raise ValueError("bundle catalog must be an object with schema_version 1.0")
    entries = catalog.get("bundles")
    if not isinstance(entries, dict):
        raise ValueError("bundle catalog must contain a bundles object")
    for bundle_id, entry in entries.items():
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?", bundle_id):
            raise ValueError(f"invalid bundle ID: {bundle_id}")
        if not isinstance(entry, dict) or entry.get("id") != bundle_id:
            raise ValueError(f"{bundle_id}: entry ID must match its catalog key")
        for field in ("name", "description", "author", "version", "license", "role"):
            text(entry.get(field), f"{bundle_id}.{field}")
        for field in ("repository", "download_url"):
            url(entry.get(field), f"{bundle_id}.{field}")
        if "documentation" in entry:
            url(entry["documentation"], f"{bundle_id}.documentation")
        requires = entry.get("requires")
        if not isinstance(requires, dict):
            raise ValueError(f"{bundle_id}.requires must be an object")
        text(requires.get("speckit_version"), f"{bundle_id}.requires.speckit_version")
        provided = entry.get("provides")
        if not isinstance(provided, dict):
            raise ValueError(f"{bundle_id}.provides must be an object")
        for kind in COMPONENTS:
            count = provided.get(kind, 0)
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise ValueError(f"{bundle_id}.provides.{kind} must be a non-negative integer")
        tags = entry.get("tags")
        if not isinstance(tags, list):
            raise ValueError(f"{bundle_id}.tags must be a list")
        for tag in tags:
            text(tag, f"{bundle_id}.tags")
        for field in ("updated_at", "sha256"):
            if field in entry:
                text(entry[field], f"{bundle_id}.{field}")
        integration = entry.get("integration")
        if integration is not None:
            if not isinstance(integration, dict):
                raise ValueError(f"{bundle_id}.integration must be an object")
            text(integration.get("id"), f"{bundle_id}.integration.id")
        if entry.get("verified") is not False:
            raise ValueError(f"{bundle_id}.verified must be false for a community bundle")
    return sorted(entries.values(), key=lambda entry: (entry["name"].casefold(), entry["id"]))


def contributions(entry: dict) -> str:
    return ", ".join(
        f"{count} {kind[:-1] if count == 1 else kind}"
        for kind in COMPONENTS
        if (count := entry["provides"].get(kind, 0))
    ) or "No components listed"


def repository_stars(bundles: list[dict]) -> dict[str, int | None]:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "spec-kit-bundle-documentation",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    repositories = {}
    for entry in bundles:
        repository = entry["repository"]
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
        return '<span class="bundle-stars">Stars unavailable</span>'
    repository = entry["repository"].rstrip("/").removesuffix(".git")
    return (
        f'<a class="bundle-stars" href="{html.escape(repository)}/stargazers" '
        f'aria-label="{count:,} GitHub repository stars" '
        f'title="Repository stars at the last documentation build">'
        f'<span aria-hidden="true">&#9734;</span> {count:,}</a>'
    )


def directory(bundles: list[dict], stars: dict[str, int | None]) -> str:
    escape = escape_metadata
    tags = sorted(
        {tag for entry in bundles for tag in entry["tags"]},
        key=lambda tag: (tag.casefold(), tag),
    )
    roles = sorted(
        {entry["role"] for entry in bundles},
        key=lambda role: (role.casefold(), role),
    )
    options = "".join(f'<option value="{escape(tag)}">{escape(tag)}</option>' for tag in tags)
    role_options = "".join(f'<option value="{escape(role)}">{escape(role)}</option>' for role in roles)
    rows = []
    for entry in bundles:
        search = " ".join(
            [entry[field] for field in ("id", "name", "description", "author", "role")]
            + entry["tags"] + [contributions(entry)]
        )
        badges = "".join(f'<span class="bundle-tag">{escape(tag)}</span>' for tag in entry["tags"])
        rows.append(
            f'<li class="bundle-entry" data-bundle-search="{escape(search)}" '
            f'data-bundle-role="{escape(entry["role"])}" '
            f'data-bundle-tags="{escape(json.dumps(entry["tags"]))}">'
            f'<div class="bundle-entry-heading"><h2><a href="bundles/{entry["id"]}.md">'
            f'{escape(entry["name"])}</a></h2><div class="bundle-entry-stats"><span class="bundle-version">'
            f'{escape(entry["version"])}</span>{star_badge(entry, stars.get(entry["repository"]))}</div></div>'
            f'<p>{escape(entry["description"])}</p>'
            f'<p class="bundle-entry-meta">By {escape(entry["author"])}'
            f' <span aria-hidden="true">&middot;</span> {escape(entry["role"])}'
            f' <span aria-hidden="true">&middot;</span> {contributions(entry)}</p>'
            f'<div class="bundle-tags" aria-label="Tags">{badges}</div></li>'
        )
    return f"""<!-- Generated by docs/generate_bundles.py; do not edit. -->
<link rel="stylesheet" href="../assets/bundle-catalog.css">
<script src="../assets/bundle-catalog.js" defer></script>
<div class="bundle-catalog" data-bundle-catalog>
<form class="bundle-controls" data-bundle-controls hidden role="search" aria-label="Find community bundles">
<div class="bundle-search"><label for="bundle-query">Search bundles</label>
<input id="bundle-query" name="q" type="search" placeholder="Name, purpose, author, or component" autocomplete="off"></div>
<div><label for="bundle-role">Role or team</label><select id="bundle-role" name="role">
<option value="">All roles and teams</option>{role_options}</select></div>
<div><label for="bundle-tag">Tag</label><select id="bundle-tag" name="tag">
<option value="">All tags</option>{options}</select></div>
<div><label for="bundle-sort">Sort</label><select id="bundle-sort" name="sort">
<option value="az">Name: A to Z</option><option value="za">Name: Z to A</option></select></div>
<button type="reset" class="bundle-reset">Clear filters</button>
</form>
<p class="bundle-result-count" data-bundle-status role="status" aria-live="polite" aria-atomic="true">{len(bundles)} bundles</p>
<p data-bundle-empty hidden>No bundles match these filters. Try another search or clear the filters.</p>
<ul class="bundle-results">{"".join(rows)}</ul>
</div>
"""


def detail(entry: dict, stars: int | None) -> str:
    escape = escape_metadata
    metadata = {
        "Bundle ID": entry["id"],
        "Catalog version": entry["version"],
        "Role or team": entry["role"],
        "Author": entry["author"],
        "Repository stars": f"{stars:,}" if stars is not None else "Unavailable",
        "License": entry["license"],
        "Requires Spec Kit": entry["requires"]["speckit_version"],
        "Integration target": (entry.get("integration") or {}).get("id", "Not specified"),
        "Provides": contributions(entry),
        "Tags": ", ".join(entry["tags"]) or "None listed",
        "Updated": entry.get("updated_at", "Not provided"),
    }
    definitions = "".join(
        f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>" for label, value in metadata.items()
    )
    checksum = (
        "<p>Before installation, compute the downloaded archive's SHA-256 and "
        "compare it with the catalog SHA-256 below. If they do not match, "
        "stop and do not install the archive.</p>"
        f'<p>Catalog SHA-256: <code>{escape(entry["sha256"])}</code></p>'
        if entry.get("sha256") else "<p>No SHA-256 digest is listed in this catalog entry.</p>"
    )
    documentation = (
        f'<a href="{escape(entry["documentation"])}">Author documentation</a>'
        if entry.get("documentation") else ""
    )
    return f"""<!-- Generated by docs/generate_bundles.py; do not edit. -->
<link rel="stylesheet" href="../../assets/bundle-catalog.css">

<div class="bundle-detail">
<p><a href="../bundles.md">Back to community bundles</a></p>
<h1>{escape(entry["name"])}</h1>
<p>{escape(entry["description"])}</p>
<p class="bundle-source-links"><a href="{escape(entry["repository"])}">View source and README</a>
{documentation}</p>
<h2>Bundle details</h2>
<dl class="bundle-metadata">{definitions}</dl>
<h2>Review before installing</h2>
<p>This bundle is independently maintained. Maintainers check catalog metadata only;
they do not review, audit, endorse, or support the bundle code or the components it installs.
You must vet the bundle manifest, component catalogs, source repositories, and exact
release before installation.</p>
<p>The community catalog is discovery-only. Installing by ID requires explicitly
adding a vetted, install-allowed bundle catalog. Bundle installation does not
register or trust companion component catalogs; inspect the author's README
for required catalogs and setup instructions.</p>
<p>After vetting, download the <a href="{escape(entry["download_url"])}">catalog-listed
release archive for version {escape(entry["version"])}</a>.</p>
{checksum}
<p>A digest checks archive integrity; it is not evidence of code review or safety.</p>
<p>For local-ZIP installation steps, follow the
<a href="../../bundles/publishing.md#test-the-distribution-path">artifact installation instructions</a>.</p>
<h2>See also</h2>
<ul><li><a href="../../bundles/catalogs.md">Bundle catalogs and component-source vetting</a></li>
<li><a href="../../bundles/cli.md">Installing and inspecting bundles</a></li>
<li><a href="../../bundles/publishing.md">Publish a community bundle</a></li></ul>
</div>
"""


def generate(catalog_path: Path, docs_path: Path, *, fetch_stars: bool = False) -> int:
    bundles = load_bundles(catalog_path)
    stars = repository_stars(bundles) if fetch_stars else {}
    pages = {f"{entry['id']}.md": detail(entry, stars.get(entry["repository"])) for entry in bundles}
    listing = directory(bundles, stars)
    details_path = docs_path / "community" / "bundles"
    details_path.mkdir(parents=True, exist_ok=True)
    for stale in details_path.glob("*.md"):
        if stale.name not in pages:
            stale.unlink()
    for name, content in pages.items():
        (details_path / name).write_text(content, encoding="utf-8")
    include_path = docs_path / "_generated"
    include_path.mkdir(parents=True, exist_ok=True)
    (include_path / "bundle-directory.md").write_text(listing, encoding="utf-8")
    return len(bundles)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=ROOT / "bundles/catalog.community.json")
    parser.add_argument("--docs", type=Path, default=ROOT / "docs")
    parser.add_argument("--fetch-stars", action="store_true", help="Fetch GitHub repository star counts at build time")
    args = parser.parse_args()
    try:
        count = generate(args.catalog, args.docs, fetch_stars=args.fetch_stars)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Bundle documentation generation failed: {exc}\n")
    print(f"Generated directory and detail pages for {count} community bundles.")


if __name__ == "__main__":
    main()
