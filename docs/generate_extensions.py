"""Generate the community extension directory and DocFX detail pages from its catalog."""

import argparse
import json
import re
from pathlib import Path

if __package__:
    from . import generate_workflows as shared
    from .generate_presets import dependencies
else:
    import generate_workflows as shared
    from generate_presets import dependencies


ROOT = Path(__file__).resolve().parent.parent
escape = shared.escape_metadata
EFFECTS = {"read-only": "Read-only", "read-write": "Read+Write"}


def tools(entry: dict) -> list[str]:
    values = entry.get("requires", {}).get("tools", [])
    if not isinstance(values, list):
        raise ValueError(f"{entry['id']}.requires.tools must be a list")
    result = []
    for tool in values:
        if not isinstance(tool, dict):
            raise ValueError(f"{entry['id']}: tool dependency must be an object")
        name = shared.text(tool.get("name"), "tool name")
        if "version" in tool:
            name += " " + shared.text(tool["version"], "tool version")
        if "required" in tool and not isinstance(tool["required"], bool):
            raise ValueError("tool required must be a boolean")
        if tool.get("required", False) is False:
            name += " (optional)"
        result.append(name)
    return result


def contributions(entry: dict) -> str:
    return ", ".join(
        f"{count} {kind[:-1] if count == 1 else kind}"
        for kind, count in entry.get("provides", {}).items()
    ) or "None listed"


def load_extensions(catalog_path: Path) -> list[dict]:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"), object_pairs_hook=shared.unique_keys)
    if not isinstance(catalog, dict) or catalog.get("schema_version") != "1.0":
        raise ValueError("extension catalog must be an object with schema_version 1.0")
    entries = catalog.get("extensions")
    if not isinstance(entries, dict):
        raise ValueError("extension catalog must contain an extensions object")
    for extension_id, entry in entries.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", extension_id):
            raise ValueError(f"invalid extension ID: {extension_id}")
        if not isinstance(entry, dict) or entry.get("id") != extension_id:
            raise ValueError(f"{extension_id}: entry ID must match its catalog key")
        for field in ("name", "description", "author", "version"):
            shared.text(entry.get(field), f"{extension_id}.{field}")
        for field in ("repository", "homepage", "documentation", "changelog", "download_url"):
            if field in entry and entry[field] != "":
                shared.url(entry[field], f"{extension_id}.{field}")
        requires = entry.get("requires", {})
        if not isinstance(requires, dict):
            raise ValueError(f"{extension_id}.requires must be an object")
        if "speckit_version" in requires:
            shared.text(requires["speckit_version"], f"{extension_id}.requires.speckit_version")
        tools(entry)
        dependencies(requires.get("extensions", []))
        provided = entry.get("provides", {})
        if not isinstance(provided, dict):
            raise ValueError(f"{extension_id}.provides must be an object")
        for kind, count in provided.items():
            shared.text(kind, f"{extension_id}.provides key")
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise ValueError(f"{extension_id}.provides.{kind} must be a non-negative integer")
        tags = entry.get("tags", [])
        if not isinstance(tags, list):
            raise ValueError(f"{extension_id}.tags must be a list")
        for tag in tags:
            shared.text(tag, f"{extension_id}.tags")
        for field in ("category", "license", "created_at", "updated_at"):
            if field in entry:
                shared.text(entry[field], f"{extension_id}.{field}")
        if "effect" in entry and (
            not isinstance(entry["effect"], str) or entry["effect"] not in EFFECTS
        ):
            raise ValueError(f"{extension_id}.effect must be read-only or read-write")
        if "sha256" in entry and (
            not isinstance(entry["sha256"], str)
            or not re.fullmatch(r"[a-fA-F0-9]{64}", entry["sha256"])
        ):
            raise ValueError(f"{extension_id}.sha256 must contain 64 hexadecimal digits")
    return sorted(entries.values(), key=lambda entry: (entry["name"].casefold(), entry["name"], entry["id"]))


def directory(extensions: list[dict], stars: dict[str, int | None]) -> str:
    def options(field: str) -> str:
        values = {value for entry in extensions
                  for value in (entry.get("tags", []) if field == "tags" else [entry.get(field)])
                  if value is not None}
        return "".join(
            f'<option value="{escape(value)}">{escape(EFFECTS.get(value, value) if field == "effect" else value)}</option>'
            for value in sorted(values, key=lambda value: (value.casefold(), value))
        )

    rows = []
    for entry in extensions:
        category = entry.get("category", "Not specified")
        effect = EFFECTS.get(entry.get("effect"), "Not specified")
        search = " ".join(
            [entry[field] for field in ("id", "name", "description", "author")]
            + [category, entry.get("effect", ""), effect] + entry.get("tags", [])
            + tools(entry) + dependencies(entry.get("requires", {}).get("extensions", []))
        )
        badges = "".join(f'<span class="workflow-tag">{escape(tag)}</span>' for tag in entry.get("tags", []))
        rows.append(
            f'<li class="workflow-entry" data-extension-search="{escape(search)}" '
            f'data-extension-category="{escape(entry.get("category", ""))}" '
            f'data-extension-effect="{escape(entry.get("effect", ""))}" '
            f'data-extension-tags="{escape(json.dumps(entry.get("tags", [])))}">'
            f'<div class="workflow-entry-heading"><h2><a href="extensions/{entry["id"]}.md">'
            f'{escape(entry["name"])}</a></h2><div class="workflow-entry-stats">'
            f'<span class="workflow-version">{escape(entry["version"])}</span>'
            f'{shared.star_badge(entry, stars.get(entry.get("repository")))}</div></div>'
            f'<p>{escape(entry["description"])}</p>'
            f'<p class="workflow-entry-meta">By {escape(entry["author"])}'
            f' <span aria-hidden="true">&middot;</span> Category: {escape(category)}'
            f' <span aria-hidden="true">&middot;</span> Effect: {escape(effect)}</p>'
            f'<div class="workflow-tags" aria-label="Tags">{badges}</div></li>'
        )
    return f"""<!-- Generated by docs/generate_extensions.py; do not edit. -->
<link rel="stylesheet" href="../assets/workflow-catalog.css">
<link rel="stylesheet" href="../assets/extension-catalog.css">
<script src="../assets/extension-catalog.js" defer></script>
<div class="workflow-catalog" data-extension-catalog>
<form class="workflow-controls extension-controls" data-extension-controls hidden role="search" aria-label="Find community extensions">
<div class="workflow-search"><label for="extension-query">Search extensions</label>
<input id="extension-query" name="q" type="search" placeholder="Name, purpose, author, or dependency" autocomplete="off"></div>
<div><label for="extension-category">Category</label><select id="extension-category" name="category">
<option value="">All categories</option>{options("category")}</select></div>
<div><label for="extension-effect">Effect</label><select id="extension-effect" name="effect">
<option value="">All effects</option>{options("effect")}</select></div>
<div><label for="extension-tag">Tag</label><select id="extension-tag" name="tag">
<option value="">All tags</option>{options("tags")}</select></div>
<div><label for="extension-sort">Sort</label><select id="extension-sort" name="sort">
<option value="az">Name: A to Z</option><option value="za">Name: Z to A</option></select></div>
<button type="reset" class="workflow-reset">Clear filters</button>
</form>
<p class="workflow-result-count" data-extension-status role="status" aria-live="polite" aria-atomic="true">{len(extensions)} extensions</p>
<p data-extension-empty hidden>No extensions match these filters. Try another search or clear the filters.</p>
<ul class="workflow-results">{"".join(rows)}</ul>
</div>
"""


def detail(entry: dict, stars: int | None) -> str:
    requires = entry.get("requires", {})
    metadata = {
        "Extension ID": entry["id"],
        "Catalog version": entry["version"],
        "Author": entry["author"],
        "Repository stars": f"{stars:,}" if stars is not None else "Unavailable",
        "Category": entry.get("category", "Not specified"),
        "Effect": EFFECTS.get(entry.get("effect"), "Not specified"),
        "License": entry.get("license", "Not provided"),
        "Requires Spec Kit": requires.get("speckit_version", "Not specified"),
        "Tool dependencies": ", ".join(tools(entry)) or "None listed",
        "Extension dependencies": ", ".join(dependencies(requires.get("extensions", []))) or "None listed",
        "Provides": contributions(entry),
        "Tags": ", ".join(entry.get("tags", [])) or "None listed",
        "Created": entry.get("created_at", "Not provided"),
        "Updated": entry.get("updated_at", "Not provided"),
    }
    definitions = "".join(f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>"
                          for label, value in metadata.items())
    links = " ".join(
        f'<a href="{escape(entry[field])}">{label}</a>'
        if entry.get(field) else f"<span>{label}: Not provided</span>"
        for field, label in (("repository", "Source repository"), ("homepage", "Homepage"),
                             ("documentation", "Author documentation"), ("changelog", "Changelog"))
    )
    archive = (
        f'<p>After vetting, download and inspect the <a href="{escape(entry["download_url"])}">'
        f'catalog-listed archive for version {escape(entry["version"])}</a>.</p>'
        if entry.get("download_url") else
        "<p>No release archive URL is listed. Consult the author for an exact release; "
        "the repository link is not an installable archive.</p>"
    )
    checksum = (
        "<p>Before installation, compute the downloaded archive's SHA-256 and compare "
        "it with the catalog SHA-256 below. If they differ, stop and do not install.</p>"
        f'<p>Catalog SHA-256: <code>{escape(entry["sha256"])}</code></p>'
        if entry.get("sha256") else
        "<p>No SHA-256 digest is listed. Obtain and verify an integrity digest from "
        "a source you trust before installation.</p>"
    )
    return f"""<!-- Generated by docs/generate_extensions.py; do not edit. -->
<link rel="stylesheet" href="../../assets/workflow-catalog.css">

<div class="workflow-detail">
<p><a href="../extensions.md">Back to community extensions</a></p>
<h1>{escape(entry["name"])}</h1>
<p>{escape(entry["description"])}</p>
<p class="workflow-source-links">{links}</p>
<h2>Extension details</h2>
<dl class="workflow-metadata">{definitions}</dl>
<p>Category, effect, requirements, and contribution counts are author-declared metadata,
not enforced permissions or a sandbox. Missing metadata does not imply compatibility
or absence of side effects. Repository stars reflect the last documentation build,
not a safety assessment.</p>
<h2>Review before installing or using</h2>
<p>This extension is independently maintained. Maintainers check catalog metadata only;
they do not review, audit, endorse, or support extension code, scripts, or dependencies.
You must vet the exact release, commands, templates, scripts, hooks, tool and extension
dependencies, credentials, network access, and side effects before installation and use.</p>
<p>The built-in community catalog is discovery-only. A listing does not make
<code>specify extension add {escape(entry["id"])}</code> installable through that source.
Inspect <code>specify extension catalog list</code> and project configuration; active
sources may have been selected by someone else. Use only separately vetted,
install-allowed catalogs or an explicitly reviewed release source.</p>
{archive}
{checksum}
<p>A digest checks archive integrity, not code safety. Direct <code>--from</code>
installation does not verify the catalog digest and downloads the archive again.
To install the exact bytes you checked, inspect and unpack the verified archive,
then use <code>specify extension add --dev &lt;local-extension-directory&gt;</code>
on its complete extension directory. See the <a href="../../extensions/cli.md#install-an-extension">installation options</a>.</p>
<p>Installation registers extension artifacts with your active integration.
Commands and hooks can execute scripts or tools with your privileges when invoked
or triggered. Review integration-specific hook behavior and test unfamiliar extensions
in a disposable project; a read-only label is not an execution restriction.</p>
<h2>See also</h2>
<ul><li><a href="../../extensions/catalogs.md">Extension catalogs and source trust</a></li>
<li><a href="../../extensions/publishing.md">Publish a community extension</a></li></ul>
</div>
"""


def generate(catalog_path: Path, docs_path: Path, *, fetch_stars: bool = False) -> int:
    extensions = load_extensions(catalog_path)
    stars = shared.repository_stars(extensions) if fetch_stars else {}
    pages = {f"{entry['id']}.md": detail(entry, stars.get(entry.get("repository"))) for entry in extensions}
    listing = directory(extensions, stars)
    details_path = docs_path / "community" / "extensions"
    details_path.mkdir(parents=True, exist_ok=True)
    for stale in details_path.glob("*.md"):
        if stale.name not in pages:
            stale.unlink()
    for name, content in pages.items():
        (details_path / name).write_text(content, encoding="utf-8")
    include_path = docs_path / "_generated"
    include_path.mkdir(parents=True, exist_ok=True)
    (include_path / "extension-directory.md").write_text(listing, encoding="utf-8")
    return len(extensions)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=ROOT / "extensions/catalog.community.json")
    parser.add_argument("--docs", type=Path, default=ROOT / "docs")
    parser.add_argument("--fetch-stars", action="store_true", help="Fetch GitHub repository stars at build time")
    args = parser.parse_args()
    try:
        count = generate(args.catalog, args.docs, fetch_stars=args.fetch_stars)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Extension documentation generation failed: {exc}\n")
    print(f"Generated directory and detail pages for {count} community extensions.")


if __name__ == "__main__":
    main()
