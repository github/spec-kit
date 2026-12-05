"""Extension directory completeness, metadata safety, controls, and build contracts."""

import copy
import io
import json
import os
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest
import yaml

from docs import generate_extensions as generator


ROOT = Path(__file__).resolve().parent.parent


class DirectoryParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entries = []
        self.links = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "li" and attrs.get("class") == "workflow-entry":
            self.entries.append(attrs)
        if tag == "a":
            self.links.append(attrs["href"])
        if tag == "script":
            self.scripts.append(attrs.get("src"))


@pytest.fixture
def catalog(tmp_path):
    entry = {
        "id": "sample", "name": "Sample Extension", "description": "Review a specification",
        "author": "Contributor", "version": "1.2.3", "license": "MIT",
        "repository": "https://github.com/example/extensions",
        "documentation": "https://example.com/README", "homepage": "https://example.com",
        "changelog": "", "download_url": "https://example.com/v1.2.3/extension.zip",
        "requires": {"speckit_version": ">=1.0.0",
                     "tools": [{"name": "git", "version": ">=2", "required": False}],
                     "extensions": [{"id": "helper", "version": ">=1", "required": True}]},
        "provides": {"commands": 2, "hooks": 1},
        "category": "docs", "effect": "read-only", "tags": ["review", "planning"],
        "stars": 987654,
    }
    data = {"schema_version": "1.0", "extensions": {"sample": entry}}
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return data, path, tmp_path / "docs"


def test_current_catalog_has_complete_static_directory_and_details(tmp_path):
    path = ROOT / "extensions/catalog.community.json"
    original = path.read_bytes()
    entries = json.loads(original)["extensions"]
    assert generator.generate(path, tmp_path) == len(entries)
    parsed = DirectoryParser()
    parsed.feed((tmp_path / "_generated/extension-directory.md").read_text(encoding="utf-8"))
    assert len(parsed.entries) == len(entries)
    assert set(parsed.links) == {f"extensions/{key}.md" for key in entries}
    assert all("hidden" not in entry for entry in parsed.entries)
    assert {page.stem for page in (tmp_path / "community/extensions").glob("*.md")} == set(entries)
    for key, entry in entries.items():
        detail = (tmp_path / f"community/extensions/{key}.md").read_text(encoding="utf-8")
        assert generator.escape(entry["name"]) in detail
        assert "discovery-only" in detail
        assert "do not review, audit, endorse, or support" in detail
        assert "not enforced permissions" in detail
        assert "with your privileges" in detail
        assert "does not verify the catalog digest" in detail
        assert "--install-allowed" not in detail
    assert path.read_bytes() == original


def test_spec_status_catalog_entry_matches_published_0_6_1_release():
    path = ROOT / "extensions/catalog.community.json"
    entry = json.loads(path.read_text(encoding="utf-8"))["extensions"]["spec-status"]
    assert entry["version"] == "0.6.1", (
        "the community catalog still advertises the superseded spec-status "
        "release; installed copies will never see the 0.6.1 update"
    )
    assert entry["download_url"] == (
        "https://github.com/tosin2013/spec-status/releases/download/v0.6.1/"
        "spec-status-extension_0.6.1.zip"
    )
    assert entry["sha256"] == (
        "df73bd09bf2f82f98ce2124c9d596a60893954d58cf25e3f2d1502e7cf6f3978"
    )
    assert entry["changelog"] == (
        "https://github.com/tosin2013/spec-status/releases/tag/v0.6.1"
    )
    assert entry["updated_at"] == "2026-12-04T00:00:00Z"
    assert entry["created_at"] == "2026-11-12T00:00:00Z"
    assert entry["downloads"] == 0
    assert entry["stars"] == 0


def test_deterministic_sorting_filters_and_deleted_pages(catalog):
    data, path, docs = catalog
    data["extensions"]["sample"].update(name="same", tags=["Review"])
    other = copy.deepcopy(data["extensions"]["sample"])
    other.update(id="other", name="Same", category="Docs", tags=["review"])
    data["extensions"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    listings = []
    for seed in ("1", "2", "3"):
        output = docs / seed
        result = subprocess.run(
            [sys.executable, str(ROOT / "docs/generate_extensions.py"),
             "--catalog", str(path), "--docs", str(output)],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True, text=True, timeout=30, check=False,
        )
        assert result.returncode == 0, result.stderr
        listings.append((output / "_generated/extension-directory.md").read_bytes())
    assert len(set(listings)) == 1
    assert listings[0].index(b"extensions/other.md") < listings[0].index(b"extensions/sample.md")
    assert listings[0].index(b'value="Docs"') < listings[0].index(b'value="docs"')
    generator.generate(path, docs)
    del data["extensions"]["other"]
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    assert not (docs / "community/extensions/other.md").exists()
    data["extensions"] = {}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert generator.generate(path, docs) == 0
    assert not list((docs / "community/extensions").glob("*.md"))


@pytest.mark.parametrize("has_digest", [True, False])
def test_dependencies_missing_metadata_and_integrity_guidance(catalog, has_digest):
    data, path, docs = catalog
    entry = data["extensions"]["sample"]
    if has_digest:
        entry["sha256"] = "a" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    detail = (docs / "community/extensions/sample.md").read_text(encoding="utf-8")
    assert "<dd>git &gt;=2 (optional)</dd>" in detail
    assert "<dd>helper &gt;=1</dd>" in detail
    assert "<dd>2 commands, 1 hook</dd>" in detail
    assert ("compute the downloaded archive's SHA-256" in detail) is has_digest
    assert ("No SHA-256 digest is listed" in detail) is not has_digest
    for field in ("category", "effect", "download_url", "requires", "provides", "tags", "repository"):
        del entry[field]
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    detail = (docs / "community/extensions/sample.md").read_text(encoding="utf-8")
    assert "<dt>Effect</dt><dd>Not specified</dd>" in detail
    assert "No release archive URL is listed" in detail
    assert "Source repository: Not provided" in detail


@pytest.mark.parametrize(("requirement", "label"), [
    ({}, "git &gt;=2 (optional)"),
    ({"required": False}, "git &gt;=2 (optional)"),
    ({"required": True}, "git &gt;=2"),
])
def test_tool_requirement_defaults_to_optional_in_generated_details(catalog, requirement, label):
    data, path, docs = catalog
    data["extensions"]["sample"]["requires"]["tools"] = [
        {"name": "git", "version": ">=2", **requirement},
    ]
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    detail = (docs / "community/extensions/sample.md").read_text(encoding="utf-8")
    assert f"<dt>Tool dependencies</dt><dd>{label}</dd>" in detail


@pytest.mark.parametrize(("field", "value"), [
    ("id", "../escape"), ("name", None), ("author", ""), ("version", 1),
    ("download_url", "javascript:alert(1)"), ("repository", "https://u:p@example.com/repo"),
    ("homepage", "http://example.com"), ("documentation", "https://example.com/\nreadme"),
    ("changelog", None), ("tags", "review"), ("tags", [None]), ("category", []),
    ("effect", "safe"), ("effect", []), ("requires", []),
    ("requires", {"speckit_version": None}), ("requires", {"tools": "git"}),
    ("requires", {"tools": [None]}), ("requires", {"tools": [{"name": "git", "required": "yes"}]}),
    ("requires", {"tools": [{"name": "git", "version": None}]}),
    ("requires", {"extensions": [{"id": "helper", "required": "yes"}]}),
    ("provides", []), ("provides", {"commands": True}), ("provides", {"hooks": -1}),
    ("sha256", "<script>"), ("sha256", 123), ("license", []),
])
def test_invalid_metadata_preserves_previous_output(catalog, field, value):
    data, path, docs = catalog
    generator.generate(path, docs)
    original = (docs / "_generated/extension-directory.md").read_bytes()
    data["extensions"]["sample"][field] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        generator.generate(path, docs)
    assert (docs / "_generated/extension-directory.md").read_bytes() == original


@pytest.mark.parametrize("content", [
    "{", "[]", '{"schema_version":"2.0","extensions":{}}',
    '{"schema_version":"1.0","extensions":[]}',
    '{"schema_version":"1.0","extensions":{},"extensions":{}}',
    '{"schema_version":"1.0","extensions":{"../escape":{}}}',
])
def test_invalid_catalog_cli_reports_failure(tmp_path, content):
    path = tmp_path / "catalog.json"
    path.write_text(content, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(ROOT / "docs/generate_extensions.py"),
         "--catalog", str(path), "--docs", str(tmp_path / "docs")],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 1
    assert "Extension documentation generation failed:" in result.stderr
    assert not (tmp_path / "docs").exists()


@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\r"])
def test_multiline_metadata_remains_literal_in_docfx(catalog, line_break):
    data, path, docs = catalog
    payload = f'<script>alert("x")</script>{line_break}{line_break}[injected](javascript:alert%281%29) & |'
    entry = data["extensions"]["sample"]
    entry.update(name=payload, description=payload, author=payload, version=payload,
                 license=payload, category=payload, tags=[payload], created_at=payload)
    entry["requires"] = {"tools": [{"name": payload}], "extensions": [payload]}
    entry["provides"] = {payload: 1}
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    for generated in (docs / "_generated/extension-directory.md", docs / "community/extensions/sample.md"):
        source = generated.read_text(encoding="utf-8")
        assert payload not in source
        assert generator.escape(payload) in source
    parsed = DirectoryParser()
    parsed.feed((docs / "_generated/extension-directory.md").read_text(encoding="utf-8"))
    assert json.loads(parsed.entries[0]["data-extension-tags"]) == [payload]
    assert parsed.entries[0]["data-extension-category"] == payload
    if shutil.which("docfx") is None:
        pytest.skip("DocFX is required for rendered Markdown verification")
    (docs / "community/extensions.md").write_text(
        "# Community Extensions\n\n[!INCLUDE [Directory](../_generated/extension-directory.md)]\n",
        encoding="utf-8",
    )
    (docs / "docfx.json").write_text(json.dumps({"build": {
        "content": [{"files": ["community/**.md"]}], "dest": "_site", "template": ["default", "modern"],
    }}), encoding="utf-8")
    result = subprocess.run(
        [shutil.which("docfx"), "docfx.json", "--logLevel", "Error"],
        cwd=docs, capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for page in ("community/extensions.html", "community/extensions/sample.html"):
        rendered = (docs / "_site" / page).read_text(encoding="utf-8")
        parsed = DirectoryParser()
        parsed.feed(rendered)
        assert not any(link.startswith("javascript:") for link in parsed.links)
        assert "[injected](javascript:alert%281%29)" in rendered
        assert '<script>alert("x")</script>' not in rendered


@pytest.mark.parametrize("response", [b'{"stargazers_count":0}', TimeoutError("GitHub timed out")])
def test_build_only_stars_use_shared_safe_lookup_not_catalog_counts(catalog, monkeypatch, capsys, response):
    data, path, docs = catalog
    other = copy.deepcopy(data["extensions"]["sample"])
    other.update(id="other", repository="https://github.com/EXAMPLE/extensions.git")
    data["extensions"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    original = path.read_bytes()
    calls = []

    def fetch(request, timeout):
        calls.append(request)
        assert timeout == 10
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(response)

    monkeypatch.setattr(generator.shared, "urlopen", fetch)
    monkeypatch.setenv("GH_TOKEN", "test-token")
    generator.generate(path, docs)
    assert not calls
    generator.generate(path, docs, fetch_stars=True)
    assert len(calls) == 1
    assert calls[0].full_url == "https://api.github.com/repos/example/extensions"
    assert calls[0].get_header("Authorization") == "Bearer test-token"
    listing = (docs / "_generated/extension-directory.md").read_text(encoding="utf-8")
    assert "987,654" not in listing
    if isinstance(response, Exception):
        assert "Warning: stars unavailable" in capsys.readouterr().err
        assert listing.count("Stars unavailable") == 2
    else:
        assert listing.count('aria-label="0 GitHub repository stars"') == 2
        assert ".git/stargazers" not in listing
    assert path.read_bytes() == original


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for directory controls")
def test_search_category_effect_tag_sort_url_empty_and_reset(catalog):
    data, path, docs = catalog
    other = copy.deepcopy(data["extensions"]["sample"])
    other.update(id="other", name="Another Extension", category="code", effect="read-write", tags=["design"])
    data["extensions"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    parsed = DirectoryParser()
    parsed.feed((docs / "_generated/extension-directory.md").read_text(encoding="utf-8"))
    result = subprocess.run(
        [shutil.which("node"), "-e", r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const entries = input.entries.map((attrs) => ({
  hidden: false,
  dataset: {
    extensionSearch: attrs["data-extension-search"],
    extensionCategory: attrs["data-extension-category"],
    extensionEffect: attrs["data-extension-effect"],
    extensionTags: attrs["data-extension-tags"],
  },
}));
const fields = Object.fromEntries(["q", "tag", "category", "effect", "sort"].map((key) => [key, {value: ""}]));
const handlers = {};
const form = {
  hidden: true, elements: {namedItem: (name) => fields[name]},
  addEventListener: (event, handler) => { handlers[event] = handler; },
};
const list = {
  children: [...entries],
  append: (entry) => {
    list.children.splice(list.children.indexOf(entry), 1);
    list.children.push(entry);
  },
};
const status = {};
const empty = {};
const elements = {
  "[data-extension-controls]": form, ".workflow-results": list,
  "[data-extension-status]": status, "[data-extension-empty]": empty,
};
let current = new URL("https://example.com/spec-kit/community/extensions.html?q=REVIEW&category=docs&effect=read-only&tag=planning&sort=za&keep=1");
vm.runInNewContext(input.script, {
  document: {querySelector: () => ({querySelector: (key) => elements[key]})},
  window: {
    location: current, history: {replaceState: (_state, _title, url) => { current = url; }},
  },
  URL, URLSearchParams,
});
const visible = () => list.children.filter((entry) => !entry.hidden);
assert.equal(form.hidden, false);
assert.equal(visible().length, 1);
assert.equal(status.textContent, "1 of 2 extensions");
fields.q.value = "missing";
handlers.input();
assert.equal(visible().length, 0);
assert.equal(empty.hidden, false);
handlers.reset();
assert.equal(visible().length, 2);
assert.equal(empty.hidden, true);
assert.equal(list.children[0].dataset.extensionCategory, "code");
assert.equal(current.search, "?keep=1");
fields.sort.value = "za";
handlers.change();
assert.equal(list.children[0].dataset.extensionCategory, "docs");
fields.category.value = "code";
handlers.change();
assert.equal(visible().length, 1);
fields.effect.value = "read-only";
handlers.change();
assert.equal(visible().length, 0);
handlers.reset();
fields.tag.value = "planning";
handlers.change();
assert.equal(visible().length, 1);
handlers.reset();
fields.q.value = "helper Contributor";
let prevented = false;
handlers.submit({preventDefault: () => { prevented = true; }});
assert.equal(prevented, true);
assert.equal(visible().length, 2);
"""],
        input=json.dumps({"entries": parsed.entries,
                          "script": (ROOT / "docs/assets/extension-catalog.js").read_text(encoding="utf-8")}),
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_extension_build_submission_contract_and_alternative_link_position():
    workflow = yaml.safe_load((ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8"))
    assert "extensions/catalog.community.json" in workflow[True]["push"]["paths"]
    assert workflow[True]["schedule"] == [{"cron": "17 4 * * 1"}]
    steps = workflow["jobs"]["build"]["steps"]
    generation = next(i for i, step in enumerate(steps)
                      if step.get("run") == "python3 docs/generate_extensions.py --fetch-stars")
    assert steps[generation]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert generation < next(i for i, step in enumerate(steps) if "docfx docfx.json" in step.get("run", ""))
    config = json.loads((ROOT / "docs/docfx.json").read_text(encoding="utf-8"))
    assert "community/extensions/*.md" in config["build"]["content"][0]["files"]
    page = (ROOT / "docs/community/extensions.md").read_text(encoding="utf-8")
    include = "[!INCLUDE [Community extension directory](../_generated/extension-directory.md)]"
    alternative = "https://speckit-community.github.io/extensions/"
    assert page.count(alternative) == 1
    assert page.index(include) < page.index("Extension Publishing Guide") < page.index(alternative)
    assert page.split("## ")[-1].startswith("Alternative community browser")
    assert "third-party" in page.split("## ")[-1]
    assert "| Extension |" not in page
    for file in (".github/workflows/add-community-extension.md",
                 ".github/skills/add-community-extension/SKILL.md"):
        source = (ROOT / file).read_text(encoding="utf-8")
        assert "Do not edit `docs/community/extensions.md`" in source
        assert "community extensions table" not in source
    publishing = (ROOT / "docs/extensions/publishing.md").read_text(encoding="utf-8")
    assert "separate Markdown listing" in publishing
    assert "04:17 UTC" in publishing
