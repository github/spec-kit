"""Catalog-derived documentation, invalid inputs, and docs deployment wiring."""

import copy
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from http.client import IncompleteRead
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "docs/generate_bundles.py"
spec = importlib.util.spec_from_file_location("generate_bundles", GENERATOR)
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)


class DirectoryParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entries = []
        self.links = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "li" and attrs.get("class") == "bundle-entry":
            self.entries.append(attrs)
        if tag == "a":
            self.links.append(attrs["href"])
        if tag == "script":
            self.scripts.append(attrs.get("src"))


@pytest.fixture
def catalog(tmp_path):
    entry = {
        "id": "sample",
        "name": "Sample Bundle",
        "description": "Adds useful context",
        "author": "Contributor",
        "version": "1.2.3",
        "license": "MIT",
        "role": "developer",
        "verified": False,
        "repository": "https://github.com/example/bundles",
        "documentation": "https://github.com/example/bundles/blob/v1.2.3/sample/README.md",
        "download_url": "https://github.com/example/bundles/releases/download/sample-v1.2.3/sample.zip",
        "requires": {
            "speckit_version": ">=1.0.0",
        },
        "provides": {"extensions": 1, "presets": 2, "steps": 0, "workflows": 1},
        "tags": ["context", "planning"],
    }
    data = {"schema_version": "1.0", "bundles": {"sample": entry}}
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return data, path, tmp_path / "docs"


def test_real_catalog_has_one_page_and_static_link_per_entry(tmp_path):
    catalog_path = ROOT / "bundles/catalog.community.json"
    entries = json.loads(catalog_path.read_text(encoding="utf-8"))["bundles"]
    assert generator.generate(catalog_path, tmp_path) == len(entries)
    listing = (tmp_path / "_generated/bundle-directory.md").read_text(encoding="utf-8")
    parsed = DirectoryParser()
    parsed.feed(listing)
    assert len(parsed.entries) == len(entries)
    assert set(parsed.links) == {f"bundles/{bundle_id}.md" for bundle_id in entries}
    assert all("hidden" not in entry for entry in parsed.entries)
    assert {page.stem for page in (tmp_path / "community/bundles").glob("*.md")} == set(entries)
    for bundle_id, entry in entries.items():
        detail = (tmp_path / f"community/bundles/{bundle_id}.md").read_text(encoding="utf-8")
        assert generator.html.escape(entry["name"]) in detail
        assert generator.html.escape(entry["download_url"]) in detail
        assert "do not review, audit, endorse, or support" in detail
        assert "after vetting" in detail.lower()
        assert "--install-allowed" not in detail


def test_generation_is_deterministic_and_removes_deleted_pages(catalog):
    data, path, docs = catalog
    other = copy.deepcopy(data["bundles"]["sample"])
    other.update(id="other", name="Another Bundle")
    data["bundles"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    first = (docs / "_generated/bundle-directory.md").read_bytes()
    assert first.index(b"Another Bundle") < first.index(b"Sample Bundle")
    generator.generate(path, docs)
    assert (docs / "_generated/bundle-directory.md").read_bytes() == first
    del data["bundles"]["other"]
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    assert not (docs / "community/bundles/other.md").exists()
    assert (docs / "community/bundles/sample.md").is_file()


def test_casefold_tied_filters_are_deterministic_across_processes(catalog):
    data, path, docs = catalog
    data["bundles"]["sample"].update(role="Developer", tags=["Context"])
    other = copy.deepcopy(data["bundles"]["sample"])
    other.update(id="other", name="Another Bundle", role="developer", tags=["context"])
    data["bundles"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    listings = []
    for seed in ("1", "2", "3", "4"):
        output = docs / seed
        result = subprocess.run(
            [sys.executable, str(GENERATOR), "--catalog", str(path), "--docs", str(output)],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True, text=True, timeout=30, check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        listings.append((output / "_generated/bundle-directory.md").read_bytes())
    assert len(set(listings)) == 1


def test_untrusted_metadata_is_text_not_markup_or_markdown(catalog):
    data, path, docs = catalog
    entry = data["bundles"]["sample"]
    payload = '<script>alert("x")</script>\n\n\r\n![x](javascript:alert(1)) & |'
    entry.update(name=payload, description=payload, author=payload, tags=[payload])
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    for generated in (
        docs / "_generated/bundle-directory.md",
        docs / "community/bundles/sample.md",
    ):
        source = generated.read_text(encoding="utf-8")
        assert payload not in source
        assert generator.escape_metadata(payload) in source
    listing = (docs / "_generated/bundle-directory.md").read_text(encoding="utf-8")
    detail = (docs / "community/bundles/sample.md").read_text(encoding="utf-8")
    parsed = DirectoryParser()
    parsed.feed(listing)
    assert parsed.scripts == ["../assets/bundle-catalog.js"]
    assert json.loads(parsed.entries[0]["data-bundle-tags"]) == [payload]
    assert generator.escape_metadata(payload) in detail
    assert "<script>" not in detail


@pytest.mark.skipif(shutil.which("docfx") is None, reason="DocFX is required to verify rendered Markdown")
@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\r"])
def test_multiline_metadata_cannot_inject_links_in_rendered_docfx(catalog, line_break):
    data, path, docs = catalog
    entry = data["bundles"]["sample"]
    payload = f"Literal text{line_break}{line_break}[injected](javascript:alert%281%29)"
    entry.update(
        name=payload, description=payload, author=payload, version=payload,
        license=payload, tags=[payload], updated_at=payload, sha256=payload,
    )
    entry["requires"] = {"speckit_version": payload}
    entry.update(role=payload, integration={"id": payload})
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    (docs / "community/bundles.md").write_text(
        "# Community Bundles\n\n"
        "[!INCLUDE [Directory](../_generated/bundle-directory.md)]\n",
        encoding="utf-8",
    )
    config = {
        "build": {
            "content": [{"files": ["community/**.md"]}],
            "dest": "_site",
            "template": ["default", "modern"],
        },
    }
    (docs / "docfx.json").write_text(json.dumps(config), encoding="utf-8")
    result = subprocess.run(
        [shutil.which("docfx"), "docfx.json", "--logLevel", "Error"],
        cwd=docs, capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for page in ("community/bundles.html", "community/bundles/sample.html"):
        rendered = (docs / "_site" / page).read_text(encoding="utf-8")
        parsed = DirectoryParser()
        parsed.feed(rendered)
        assert not any(link.startswith("javascript:") for link in parsed.links)
        assert "[injected](javascript:alert%281%29)" in rendered


def test_optional_metadata_and_component_counts_are_present(catalog):
    _, path, docs = catalog
    generator.generate(path, docs)
    detail = (docs / "community/bundles/sample.md").read_text(encoding="utf-8")
    assert "1 extension, 2 presets, 1 workflow" in detail
    assert "<dt>Role or team</dt><dd>developer</dd>" in detail
    assert "<dt>Integration target</dt><dd>Not specified</dd>" in detail
    assert "Not provided" in detail
    assert "No SHA-256 digest is listed" in detail


@pytest.mark.parametrize("has_digest", [True, False])
def test_archive_installation_guidance_requires_matching_catalog_digest(catalog, has_digest):
    data, path, docs = catalog
    digest = "a" * 64
    if has_digest:
        data["bundles"]["sample"]["sha256"] = digest
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    detail = (docs / "community/bundles/sample.md").read_text(encoding="utf-8")
    instruction = "compute the downloaded archive's SHA-256"
    if has_digest:
        assert instruction in detail
        assert "compare it with the catalog SHA-256 below" in detail
        assert "If they do not match, stop and do not install the archive." in detail
        assert detail.index(instruction) < detail.index("artifact installation instructions")
        assert f"<code>{digest}</code>" in detail
        assert "No SHA-256 digest is listed" not in detail
    else:
        assert instruction not in detail
        assert "No SHA-256 digest is listed" in detail
        assert "Catalog SHA-256: <code>" not in detail


def test_optional_author_documentation_and_integration_follow_bundle_schema(catalog):
    data, path, docs = catalog
    entry = data["bundles"]["sample"]
    del entry["documentation"]
    entry["integration"] = {"id": "copilot"}
    entry["sha256"] = "a" * 64
    entry["provides"]["steps"] = 1
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    detail = (docs / "community/bundles/sample.md").read_text(encoding="utf-8")
    assert "View source and README" in detail
    assert "Author documentation" not in detail
    assert "<dt>Integration target</dt><dd>copilot</dd>" in detail
    assert "1 extension, 2 presets, 1 step, 1 workflow" in detail
    assert "a" * 64 in detail
    assert "register or trust companion component catalogs" in detail
    assert "install-allowed bundle catalog" in detail
    entry["integration"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    assert "<dt>Integration target</dt><dd>Not specified</dd>" in (
        docs / "community/bundles/sample.md"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize("bundle_id", ["2", "team.setup", "team_setup", "team-setup"])
def test_bundle_ids_follow_bundle_not_preset_contract(catalog, bundle_id):
    data, path, docs = catalog
    entry = data["bundles"].pop("sample")
    entry["id"] = bundle_id
    data["bundles"][bundle_id] = entry
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    assert (docs / f"community/bundles/{bundle_id}.md").is_file()


@pytest.mark.parametrize(("field", "value"), [
    ("id", "../escape"),
    ("name", None),
    ("repository", "javascript:alert(1)"),
    ("documentation", "https://user:secret@example.com/readme"),
    ("download_url", "https://example.com/\narchive.zip"),
    ("tags", "context"),
    ("provides", {"extensions": -1}),
    ("provides", {"presets": True}),
    ("provides", {"steps": "1"}),
    ("provides", {"workflows": None}),
    ("requires", {"speckit_version": None}),
    ("role", None),
    ("integration", {}),
    ("integration", "copilot"),
    ("verified", True),
    ("verified", 0),
])
def test_invalid_metadata_fails_before_replacing_existing_output(catalog, field, value):
    data, path, docs = catalog
    generator.generate(path, docs)
    original = (docs / "_generated/bundle-directory.md").read_bytes()
    data["bundles"]["sample"][field] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        generator.generate(path, docs)
    assert (docs / "_generated/bundle-directory.md").read_bytes() == original
    assert (docs / "community/bundles/sample.md").is_file()


@pytest.mark.parametrize("content", [
    "{", "[]", '{"schema_version":"2.0","bundles":{}}',
    '{"schema_version":"1.0","bundles":[]}',
    '{"schema_version":"1.0","bundles":{},"bundles":{}}',
    '{"schema_version":"1.0","bundles":{"../escape":{}}}',
])
def test_invalid_catalog_cli_reports_failure_without_output(tmp_path, content):
    path = tmp_path / "catalog.json"
    path.write_text(content, encoding="utf-8")
    docs = tmp_path / "docs"
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--catalog", str(path), "--docs", str(docs)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 1
    assert "Bundle documentation generation failed:" in result.stderr
    assert not docs.exists()


def test_empty_catalog_produces_a_readable_empty_directory(catalog):
    data, path, docs = catalog
    data["bundles"] = {}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert generator.generate(path, docs) == 0
    assert "0 bundles" in (docs / "_generated/bundle-directory.md").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required to exercise directory controls")
def test_search_role_tag_sort_empty_state_and_reset(catalog):
    data, path, docs = catalog
    other = copy.deepcopy(data["bundles"]["sample"])
    other.update(id="other", name="Another Bundle", role="architect", tags=["design"])
    data["bundles"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    parsed = DirectoryParser()
    parsed.feed((docs / "_generated/bundle-directory.md").read_text(encoding="utf-8"))
    result = subprocess.run(
        [shutil.which("node"), "-e", r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const entries = input.entries.map((attrs) => ({
  hidden: false,
  dataset: {
    bundleSearch: attrs["data-bundle-search"],
    bundleRole: attrs["data-bundle-role"],
    bundleTags: attrs["data-bundle-tags"],
  },
}));
const fields = Object.fromEntries(["q", "tag", "role", "sort"].map((key) => [key, {value: ""}]));
const handlers = {};
const form = {
  hidden: true,
  elements: {namedItem: (name) => fields[name]},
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
  "[data-bundle-controls]": form, ".bundle-results": list,
  "[data-bundle-status]": status, "[data-bundle-empty]": empty,
};
let current = new URL("https://example.com/community/bundles.html?q=CONTEXT&role=developer&tag=planning&sort=za&keep=1");
vm.runInNewContext(input.script, {
  document: {querySelector: () => ({querySelector: (key) => elements[key]})},
  window: {
    location: current,
    history: {replaceState: (_state, _title, url) => { current = url; }},
  },
  URL, URLSearchParams,
});
const visible = () => list.children.filter((entry) => !entry.hidden);
assert.equal(form.hidden, false);
assert.equal(visible().length, 1);
assert.equal(visible()[0].dataset.bundleRole, "developer");
assert.equal(status.textContent, "1 of 2 bundles");
fields.q.value = "missing";
handlers.input();
assert.equal(visible().length, 0);
assert.equal(empty.hidden, false);
handlers.reset();
assert.equal(visible().length, 2);
assert.equal(empty.hidden, true);
assert.equal(list.children[0].dataset.bundleRole, "architect");
assert.equal(current.search, "?keep=1");
fields.sort.value = "za";
handlers.change();
assert.equal(list.children[0].dataset.bundleRole, "developer");
fields.role.value = "architect";
handlers.change();
assert.equal(visible().length, 1);
assert.equal(visible()[0].dataset.bundleRole, "architect");
fields.tag.value = "planning";
handlers.change();
assert.equal(visible().length, 0);
handlers.reset();
fields.q.value = "Sample Contributor";
let prevented = false;
handlers.submit({preventDefault: () => { prevented = true; }});
assert.equal(prevented, true);
assert.equal(visible().length, 1);
assert.equal(visible()[0].dataset.bundleRole, "developer");
"""],
        input=json.dumps({
            "entries": parsed.entries,
            "script": (ROOT / "docs/assets/bundle-catalog.js").read_text(encoding="utf-8"),
        }),
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_catalog_updates_trigger_normal_generation_before_docfx():
    workflow = yaml.safe_load((ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8"))
    assert "bundles/catalog.community.json" in workflow[True]["push"]["paths"]
    assert workflow[True]["schedule"] == [{"cron": "17 4 * * 1"}]
    assert workflow["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    assert workflow["jobs"]["build"]["if"] == "github.repository == 'github/spec-kit'"
    assert "publication" not in workflow["jobs"]["build"].get("outputs", {})
    steps = workflow["jobs"]["build"]["steps"]
    generation = next(index for index, step in enumerate(steps) if step.get("run") == "python3 docs/generate_bundles.py --fetch-stars")
    assert steps[generation]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    build = next(index for index, step in enumerate(steps) if "docfx docfx.json" in step.get("run", ""))
    assert generation < build
    config = json.loads((ROOT / "docs/docfx.json").read_text(encoding="utf-8"))
    assert "community/bundles/*.md" in config["build"]["content"][0]["files"]
    assert "assets/**" in config["build"]["resource"][0]["files"]
    assert all("if" not in step for step in steps)
    assert workflow["jobs"]["deploy"]["if"] == "github.repository == 'github/spec-kit'"


def test_submissions_only_edit_catalog_not_generated_documentation():
    source = (ROOT / ".github/workflows/add-community-bundle.md").read_text(encoding="utf-8")
    frontmatter = yaml.safe_load(source.split("---", 2)[1])
    allowed = frontmatter["safe-outputs"]["create-pull-request"]["allowed-files"]
    assert allowed == ["bundles/catalog.community.json"]
    assert "--docs docs/community/bundles.md" not in source


def test_stars_are_fetched_once_per_repository_and_rendered_on_both_pages(catalog, monkeypatch):
    data, path, docs = catalog
    other = copy.deepcopy(data["bundles"]["sample"])
    other.update(id="other", name="Another Bundle", repository="https://github.com/EXAMPLE/bundles.git")
    data["bundles"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    calls = []

    def fetch(request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(b'{"stargazers_count": 1234}')

    monkeypatch.setattr(generator, "urlopen", fetch)
    monkeypatch.setenv("GH_TOKEN", "test-token")
    generator.generate(path, docs, fetch_stars=True)
    assert len(calls) == 1
    request, timeout = calls[0]
    assert request.full_url == "https://api.github.com/repos/example/bundles"
    assert request.get_header("Authorization") == "Bearer test-token"
    assert timeout == 10
    listing = (docs / "_generated/bundle-directory.md").read_text(encoding="utf-8")
    assert listing.count('aria-label="1,234 GitHub repository stars"') == 2
    assert ".git/stargazers" not in listing
    for bundle_id in data["bundles"]:
        detail = (docs / f"community/bundles/{bundle_id}.md").read_text(encoding="utf-8")
        assert "<dt>Repository stars</dt><dd>1,234</dd>" in detail


@pytest.mark.parametrize("response", [
    b"invalid JSON", b"[]", b"{}", b'{"stargazers_count":true}',
    b'{"stargazers_count":-1}', b'{"stargazers_count":"12"}',
])
def test_invalid_star_responses_are_reported_as_unavailable(catalog, monkeypatch, capsys, response):
    _, path, docs = catalog
    monkeypatch.setattr(generator, "urlopen", lambda *args, **kwargs: io.BytesIO(response))
    generator.generate(path, docs, fetch_stars=True)
    assert "Warning: stars unavailable for example/bundles:" in capsys.readouterr().err
    assert "Stars unavailable" in (docs / "_generated/bundle-directory.md").read_text(encoding="utf-8")
    assert "<dt>Repository stars</dt><dd>Unavailable</dd>" in (
        docs / "community/bundles/sample.md"
    ).read_text(encoding="utf-8")


def test_star_network_failure_does_not_prevent_building_documentation(catalog, monkeypatch, capsys):
    _, path, docs = catalog

    def fail(*args, **kwargs):
        raise TimeoutError("GitHub lookup timed out")

    monkeypatch.setattr(generator, "urlopen", fail)
    assert generator.generate(path, docs, fetch_stars=True) == 1
    assert "GitHub lookup timed out" in capsys.readouterr().err
    assert "Stars unavailable" in (docs / "_generated/bundle-directory.md").read_text(encoding="utf-8")


def test_truncated_star_response_does_not_prevent_building_documentation(catalog, monkeypatch, capsys):
    _, path, docs = catalog

    class TruncatedResponse(io.BytesIO):
        def read(self, *args):
            raise IncompleteRead(b'{"stargazers_count":', 10)

    monkeypatch.setattr(generator, "urlopen", lambda *args, **kwargs: TruncatedResponse())
    assert generator.generate(path, docs, fetch_stars=True) == 1
    assert "IncompleteRead" in capsys.readouterr().err
    assert "Stars unavailable" in (docs / "_generated/bundle-directory.md").read_text(encoding="utf-8")
    assert "<dt>Repository stars</dt><dd>Unavailable</dd>" in (
        docs / "community/bundles/sample.md"
    ).read_text(encoding="utf-8")


def test_zero_stars_is_a_real_count_and_no_token_is_required(catalog, monkeypatch):
    _, path, docs = catalog
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def fetch(request, timeout):
        assert request.get_header("Authorization") is None
        return io.BytesIO(b'{"stargazers_count":0}')

    monkeypatch.setattr(generator, "urlopen", fetch)
    generator.generate(path, docs, fetch_stars=True)
    assert 'aria-label="0 GitHub repository stars"' in (
        docs / "_generated/bundle-directory.md"
    ).read_text(encoding="utf-8")


def test_non_github_repositories_never_receive_the_token(catalog, monkeypatch, capsys):
    data, path, docs = catalog
    data["bundles"]["sample"]["repository"] = "https://example.com/bundles"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("GH_TOKEN", "test-token")

    def unexpected_request(*args, **kwargs):
        pytest.fail("A non-GitHub repository must not cause an API request")

    monkeypatch.setattr(generator, "urlopen", unexpected_request)
    generator.generate(path, docs, fetch_stars=True)
    assert "not a GitHub repository URL" in capsys.readouterr().err
