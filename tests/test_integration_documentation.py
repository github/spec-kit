"""Community integration generation, progressive controls, safety and deployment."""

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

from docs import generate_integrations as generator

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
        "name": "Sample Adapter", "description": "Connect a coding agent",
        "version": "1.2.3", "author": "Contributor", "license": "MIT",
        "repository": "https://github.com/example/adapter",
        "download_url": "https://example.com/v1.2.3/adapter.zip",
        "requires": {"speckit_version": ">=1.1.2.dev0",
                     "tools": [{"name": "sample-cli", "version": ">=2"}]},
        "tags": ["cli", "review"], "stars": 987654,
    }
    data = {"schema_version": "1.0", "integrations": {"sample": entry}}
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return data, path, tmp_path / "docs"


def test_empty_state_has_no_misleading_controls_or_mutation(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"schema_version": "1.0", "integrations": {}}), encoding="utf-8")
    original = path.read_bytes()
    monkeypatch.setattr(generator.shared, "urlopen", lambda *a, **k: pytest.fail("empty catalog fetch"))
    assert generator.generate(path, tmp_path, fetch_stars=True) == 0
    listing = (tmp_path / "_generated/integration-directory.md").read_text(encoding="utf-8")
    assert "No community integrations yet" in listing
    assert "built-in integrations" in listing
    assert "catalog submission guide" in listing
    assert all(value not in listing for value in ("<form", "<script", "<select", "<input", "0 integrations"))
    assert not list((tmp_path / "community/integrations").glob("*.md"))
    assert path.read_bytes() == original


@pytest.mark.parametrize("source", ["production", "populated-fixture"])
def test_catalog_smoke_derives_expected_output_from_entries(catalog, source):
    _, fixture_path, docs = catalog
    path = ROOT / "integrations/catalog.community.json" if source == "production" else fixture_path
    original = path.read_bytes()
    entries = json.loads(original)["integrations"]
    assert generator.generate(path, docs) == len(entries)
    parsed = DirectoryParser()
    parsed.feed((docs / "_generated/integration-directory.md").read_text(encoding="utf-8"))
    assert len(parsed.entries) == len(entries)
    assert {page.stem for page in (docs / "community/integrations").glob("*.md")} == set(entries)
    for key in entries:
        assert f"integrations/{key}.md" in parsed.links
    assert path.read_bytes() == original


def test_populated_static_listing_optional_id_details_and_transition(catalog):
    data, path, docs = catalog
    original = path.read_bytes()
    assert generator.generate(path, docs) == 1
    listing = (docs / "_generated/integration-directory.md").read_text(encoding="utf-8")
    parsed = DirectoryParser()
    parsed.feed(listing)
    assert len(parsed.entries) == 1
    assert "hidden" not in parsed.entries[0]
    assert parsed.links == ["integrations/sample.md"]
    assert "data-integration-controls hidden" in listing
    detail = (docs / "community/integrations/sample.md").read_text(encoding="utf-8")
    for text in ("discovery-only", "do not review, audit, endorse, or support",
                 "your user permissions", "no direct-URL or local", "metadata only",
                 "Neither <code>--force</code>", "root", "integration.yml",
                 "__init__.py", "IntegrationBase", "No SHA-256 digest",
                 "<dd>sample-cli &gt;=2</dd>"):
        assert text in detail
    assert "--from" not in detail and "--dev" not in detail
    assert path.read_bytes() == original
    data["integrations"] = {}
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    assert not (docs / "community/integrations/sample.md").exists()
    assert "No community integrations yet" in (docs / "_generated/integration-directory.md").read_text()
    path.write_bytes(original)
    generator.generate(path, docs)
    assert (docs / "community/integrations/sample.md").exists()


def test_missing_metadata_and_integrity_guidance(catalog):
    data, path, docs = catalog
    entry = data["integrations"]["sample"]
    entry["sha256"] = "a" * 64
    entry["requires"]["tools"].append({"name": "helper", "required": False})
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    detail = (docs / "community/integrations/sample.md").read_text(encoding="utf-8")
    assert "helper (optional)" in detail
    assert "installer checks this digest" in detail
    assert "a" * 64 in detail
    for field in ("author", "repository", "license", "requires", "tags", "download_url", "sha256"):
        del entry[field]
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    detail = (docs / "community/integrations/sample.md").read_text(encoding="utf-8")
    assert "<dt>Author</dt><dd>Not provided</dd>" in detail
    assert "<dt>Requires Spec Kit</dt><dd>Not specified</dd>" in detail
    assert "<dt>Tool requirements</dt><dd>None listed</dd>" in detail
    assert "Source repository: Not provided" in detail
    assert "No package archive URL is listed" in detail


@pytest.mark.parametrize("requirements", [
    {"tools": None}, {"tools": []}, {"tools": [{"name": "agent", "version": ""}]},
])
def test_descriptor_optional_tool_requirements(catalog, requirements):
    data, path, docs = catalog
    data["integrations"]["sample"]["requires"] = requirements
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    detail = (docs / "community/integrations/sample.md").read_text(encoding="utf-8")
    expected = "agent" if requirements.get("tools") else "None listed"
    assert f"<dt>Tool requirements</dt><dd>{expected}</dd>" in detail


@pytest.mark.parametrize("url", [
    "https://example.com/v1/adapter.zip", "http://localhost:8000/adapter.zip",
    "http://127.0.0.2/adapter.tgz", "http://[::1]:8000/adapter.tar.gz",
])
def test_supported_archive_url_schemes(catalog, url):
    data, path, docs = catalog
    data["integrations"]["sample"]["download_url"] = url
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    assert f'href="{url}"' in (docs / "community/integrations/sample.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("field", "value"), [
    ("id", "../escape"), ("name", None), ("author", ""), ("version", 1),
    ("download_url", "javascript:alert(1)"), ("repository", "https://u:p@example.com/repo"),
    ("download_url", "http://example.com/adapter.zip"),
    ("download_url", "http://localhost.example.com/adapter.zip"),
    ("download_url", "http://user:password@localhost/adapter.zip"),
    ("repository", "https://example.com/\nreadme"), ("tags", "cli"), ("tags", [None]),
    ("requires", []), ("requires", {"speckit_version": None}),
    ("requires", {"tools": "git"}), ("requires", {"tools": [None]}),
    ("requires", {"tools": [{"name": "git", "required": "yes"}]}),
    ("requires", {"tools": [{"name": "git", "version": None}]}),
    ("sha256", "<script>"), ("sha256", 123), ("license", []),
])
def test_invalid_metadata_preserves_previous_output(catalog, field, value):
    data, path, docs = catalog
    generator.generate(path, docs)
    original = (docs / "_generated/integration-directory.md").read_bytes()
    data["integrations"]["sample"][field] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        generator.generate(path, docs)
    assert (docs / "_generated/integration-directory.md").read_bytes() == original


@pytest.mark.parametrize("content", [
    "{", "[]", '{"schema_version":"2.0","integrations":{}}',
    '{"schema_version":"1.0","integrations":[]}',
    '{"schema_version":"1.0","integrations":{},"integrations":{}}',
    '{"schema_version":"1.0","integrations":{"../escape":{}}}',
    '{"schema_version":"1.0","integrations":{"con":{}}}',
    '{"schema_version":"1.0","integrations":{"com1":{}}}',
])
def test_invalid_catalog_cli_reports_failure(tmp_path, content):
    path = tmp_path / "catalog.json"
    path.write_text(content, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(ROOT / "docs/generate_integrations.py"),
         "--catalog", str(path), "--docs", str(tmp_path / "docs")],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 1
    assert "Integration documentation generation failed:" in result.stderr
    assert not (tmp_path / "docs").exists()


def test_deterministic_sorting_and_case_sensitive_tag_options(catalog):
    data, path, docs = catalog
    data["integrations"]["sample"].update(name="same", tags=["Review"])
    other = copy.deepcopy(data["integrations"]["sample"])
    other.update(name="Same", tags=["review"])
    data["integrations"]["2-other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    listings = []
    for seed in ("1", "2"):
        output = docs / seed
        result = subprocess.run(
            [sys.executable, str(ROOT / "docs/generate_integrations.py"),
             "--catalog", str(path), "--docs", str(output)],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True, text=True, timeout=30, check=False,
        )
        assert result.returncode == 0, result.stderr
        listings.append((output / "_generated/integration-directory.md").read_bytes())
    assert listings[0] == listings[1]
    assert listings[0].index(b"integrations/2-other.md") < listings[0].index(b"integrations/sample.md")
    assert listings[0].index(b'value="Review"') < listings[0].index(b'value="review"')


@pytest.mark.parametrize("response", [b'{"stargazers_count":0}', TimeoutError("GitHub timed out")])
def test_stars_are_build_only_deduplicated_and_never_catalog_counts(catalog, monkeypatch, capsys, response):
    data, path, docs = catalog
    data["integrations"]["other"] = {
        **data["integrations"]["sample"], "repository": "https://github.com/EXAMPLE/adapter.git",
    }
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
    generator.generate(path, docs)
    assert not calls
    generator.generate(path, docs, fetch_stars=True)
    assert len(calls) == 1
    assert calls[0].full_url == "https://api.github.com/repos/example/adapter"
    listing = (docs / "_generated/integration-directory.md").read_text(encoding="utf-8")
    assert "987,654" not in listing
    if isinstance(response, Exception):
        assert "Warning: stars unavailable" in capsys.readouterr().err
        assert listing.count("Stars unavailable") == 2
    else:
        assert listing.count('aria-label="0 GitHub repository stars"') == 2
        assert ".git/stargazers" not in listing
    assert path.read_bytes() == original


@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\r"])
def test_safe_metadata_in_actual_docfx_output(catalog, line_break):
    data, path, docs = catalog
    payload = f'<script>alert("x")</script>{line_break}{line_break}[injected](javascript:alert%281%29) & |'
    entry = data["integrations"]["sample"]
    entry.update(name=payload, description=payload, author=payload, license=payload, tags=[payload])
    entry["requires"] = {"tools": [{"name": payload}]}
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    parsed = DirectoryParser()
    parsed.feed((docs / "_generated/integration-directory.md").read_text(encoding="utf-8"))
    assert json.loads(parsed.entries[0]["data-integration-tags"]) == [payload]
    for generated in (docs / "_generated/integration-directory.md", docs / "community/integrations/sample.md"):
        source = generated.read_text(encoding="utf-8")
        assert payload not in source
        assert generator.escape(payload) in source
    if shutil.which("docfx") is None:
        pytest.skip("DocFX is required for rendered Markdown verification")
    (docs / "community/integrations.md").write_text(
        "# Community Integrations\n\n[!INCLUDE [Directory](../_generated/integration-directory.md)]\n",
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
    for page in ("community/integrations.html", "community/integrations/sample.html"):
        rendered = (docs / "_site" / page).read_text(encoding="utf-8")
        parsed = DirectoryParser()
        parsed.feed(rendered)
        assert not any(link.startswith("javascript:") for link in parsed.links)
        assert "[injected](javascript:alert%281%29)" in rendered
        assert '<script>alert("x")</script>' not in rendered


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for controls")
def test_search_tag_sort_url_reset_and_empty_page_guard(catalog):
    data, path, docs = catalog
    data["integrations"]["other"] = {
        **data["integrations"]["sample"], "name": "Another Adapter", "tags": ["ide"],
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    parsed = DirectoryParser()
    parsed.feed((docs / "_generated/integration-directory.md").read_text(encoding="utf-8"))
    result = subprocess.run(
        [shutil.which("node"), "-e", r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
vm.runInNewContext(input.script, {document: {querySelector: () => null}});
const entries = input.entries.map((attrs) => ({
  hidden: false, dataset: {
    integrationSearch: attrs["data-integration-search"],
    integrationTags: attrs["data-integration-tags"],
  },
}));
const fields = Object.fromEntries(["q", "tag", "sort"].map((key) => [key, {value: ""}]));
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
  "[data-integration-controls]": form, ".workflow-results": list,
  "[data-integration-status]": status, "[data-integration-empty]": empty,
};
let current = new URL("https://example.com/spec-kit/community/integrations.html?q=CONNECT&tag=cli&sort=za&keep=1");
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
assert.equal(status.textContent, "1 of 2 integrations");
fields.q.value = "missing";
handlers.input();
assert.equal(visible().length, 0);
assert.equal(empty.hidden, false);
handlers.reset();
assert.equal(visible().length, 2);
assert.equal(empty.hidden, true);
assert.equal(current.pathname, "/spec-kit/community/integrations.html");
assert.equal(current.search, "?keep=1");
fields.sort.value = "za";
handlers.change();
assert.equal(list.children[0].dataset.integrationTags, '["cli", "review"]');
fields.tag.value = "ide";
handlers.change();
assert.equal(visible().length, 1);
handlers.reset();
fields.q.value = "Contributor sample-cli";
let prevented = false;
handlers.submit({preventDefault: () => { prevented = true; }});
assert.equal(prevented, true);
assert.equal(visible().length, 2);
"""],
        input=json.dumps({"entries": parsed.entries,
                          "script": (ROOT / "docs/assets/integration-catalog.js").read_text(encoding="utf-8")}),
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_build_submission_and_generated_output_contracts():
    workflow = yaml.safe_load((ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8"))
    assert "integrations/catalog.community.json" in workflow[True]["push"]["paths"]
    assert workflow[True]["schedule"] == [{"cron": "17 4 * * 1"}]
    steps = workflow["jobs"]["build"]["steps"]
    generation = next(i for i, step in enumerate(steps)
                      if step.get("run") == "python3 docs/generate_integrations.py --fetch-stars")
    assert steps[generation]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert generation < next(i for i, step in enumerate(steps) if "docfx docfx.json" in step.get("run", ""))
    config = json.loads((ROOT / "docs/docfx.json").read_text(encoding="utf-8"))
    assert "community/integrations/*.md" in config["build"]["content"][0]["files"]
    page = (ROOT / "docs/community/integrations.md").read_text(encoding="utf-8")
    assert "[!INCLUDE [Community integration directory](../_generated/integration-directory.md)]" in page
    assert "submit a catalog PR" in page
    assert "no direct-URL or local installation route" in page
    guide = (ROOT / "docs/integrations/contributing.md").read_text(encoding="utf-8")
    assert "Do not edit `docs/community/integrations.md`" in guide
    assert "04:17 UTC" in guide
    assert "Open a pull request" in guide
