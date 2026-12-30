"""Catalog-derived workflow documentation, controls, failures, and build wiring."""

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
GENERATOR = ROOT / "docs/generate_workflows.py"
spec = importlib.util.spec_from_file_location("generate_workflows", GENERATOR)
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
        if tag == "li" and attrs.get("class") == "workflow-entry":
            self.entries.append(attrs)
        if tag == "a":
            self.links.append(attrs["href"])
        if tag == "script":
            self.scripts.append(attrs.get("src"))


@pytest.fixture
def catalog(tmp_path):
    entry = {
        "id": "sample",
        "name": "Sample Workflow",
        "description": "Review a specification",
        "author": "Contributor",
        "version": "1.2.3",
        "license": "MIT",
        "repository": "https://github.com/example/workflows",
        "documentation": "https://github.com/example/workflows/blob/v1.2.3/README.md",
        "changelog": "https://github.com/example/workflows/blob/v1.2.3/CHANGELOG.md",
        "url": "https://example.com/v1.2.3/workflow.yml",
        "requires": {"speckit_version": ">=1.0.0", "integrations": {"any": ["copilot", "claude"]}},
        "tags": ["review", "planning"],
    }
    data = {"schema_version": "1.0", "workflows": {"sample": entry}}
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return data, path, tmp_path / "docs"


def test_real_catalog_has_complete_static_directory_and_detail_per_entry(tmp_path):
    path = ROOT / "workflows/catalog.community.json"
    original = path.read_bytes()
    entries = json.loads(original)["workflows"]
    assert generator.generate(path, tmp_path) == len(entries)
    parsed = DirectoryParser()
    parsed.feed((tmp_path / "_generated/workflow-directory.md").read_text(encoding="utf-8"))
    assert len(parsed.entries) == len(entries)
    assert set(parsed.links) == {f"workflows/{workflow_id}.md" for workflow_id in entries}
    assert all("hidden" not in entry for entry in parsed.entries)
    assert {page.stem for page in (tmp_path / "community/workflows").glob("*.md")} == set(entries)
    for workflow_id, entry in entries.items():
        detail = (tmp_path / f"community/workflows/{workflow_id}.md").read_text(encoding="utf-8")
        assert generator.escape_metadata(entry["name"]) in detail
        assert generator.escape_metadata(entry["url"]) in detail
        assert "discovery-only" in detail
        assert "do not review, audit, endorse, or support" in detail
        assert "shell commands" in detail and "environment values" in detail
        assert "not a dry run" in detail
        assert "--install-allowed" not in detail
    assert path.read_bytes() == original


def test_generation_is_deterministic_and_removes_deleted_pages(catalog):
    data, path, docs = catalog
    other = copy.deepcopy(data["workflows"]["sample"])
    other.update(id="other", name="Another Workflow")
    data["workflows"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    first = (docs / "_generated/workflow-directory.md").read_bytes()
    assert first.index(b"Another Workflow") < first.index(b"Sample Workflow")
    generator.generate(path, docs)
    assert (docs / "_generated/workflow-directory.md").read_bytes() == first
    del data["workflows"]["other"]
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    assert not (docs / "community/workflows/other.md").exists()
    assert (docs / "community/workflows/sample.md").is_file()


def test_casefold_tied_filters_and_names_have_deterministic_tie_breakers(catalog):
    data, path, docs = catalog
    data["workflows"]["sample"].update(name="Same", tags=["Review"])
    data["workflows"]["sample"]["requires"]["integrations"]["any"] = ["Copilot"]
    other = copy.deepcopy(data["workflows"]["sample"])
    other.update(id="other", name="same", tags=["review"])
    other["requires"]["integrations"]["any"] = ["copilot"]
    data["workflows"]["other"] = other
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
        listings.append((output / "_generated/workflow-directory.md").read_bytes())
    assert len(set(listings)) == 1
    assert listings[0].index(b"workflows/other.md") < listings[0].index(b"workflows/sample.md")


def test_optional_fields_are_not_invented_and_empty_catalog_is_readable(catalog, monkeypatch):
    data, path, docs = catalog
    entry = data["workflows"]["sample"]
    for field in ("repository", "documentation", "changelog", "requires", "tags", "license"):
        del entry[field]
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(generator, "urlopen", lambda *args, **kwargs: pytest.fail("No repository to fetch"))
    generator.generate(path, docs, fetch_stars=True)
    detail = (docs / "community/workflows/sample.md").read_text(encoding="utf-8")
    assert "<dt>Declared integrations</dt><dd>Not specified</dd>" in detail
    assert "<dt>Requires Spec Kit</dt><dd>Not specified</dd>" in detail
    assert "No source repository or documentation links listed" in detail
    assert "No SHA-256 digest is listed" in detail
    assert "Obtain and verify an integrity digest" in detail
    assert "Unavailable" in detail
    data["workflows"] = {}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert generator.generate(path, docs) == 0
    assert "0 workflows" in (docs / "_generated/workflow-directory.md").read_text(encoding="utf-8")
    assert not (docs / "community/workflows/sample.md").exists()


@pytest.mark.parametrize("has_digest", [True, False])
def test_workflow_artifact_vetting_and_digest_guidance(catalog, has_digest):
    data, path, docs = catalog
    if has_digest:
        data["workflows"]["sample"]["sha256"] = "a" * 64
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    detail = (docs / "community/workflows/sample.md").read_text(encoding="utf-8")
    assert ("compute the downloaded artifact's SHA-256" in detail) is has_digest
    assert ("No SHA-256 digest is listed" in detail) is not has_digest
    if has_digest:
        assert "compare it with the catalog SHA-256 below" in detail
        assert "stop and do not install the artifact" in detail
        assert f"<code>{'a' * 64}</code>" in detail
    assert "does not use catalog digest\nverification" in detail
    assert "raw YAML does not include adjacent scripts or resources" in detail
    assert "<dt>Declared integrations</dt><dd>Any of: copilot, claude</dd>" in detail
    assert 'href="https://github.com/example/workflows/blob/v1.2.3/CHANGELOG.md"' in detail
    assert "not enforced permissions" in detail


@pytest.mark.parametrize(("field", "value"), [
    ("id", "../escape"), ("name", None), ("author", ""), ("version", 1),
    ("url", "javascript:alert(1)"), ("repository", "https://user:secret@example.com/repo"),
    ("documentation", "https://example.com/\nreadme"), ("changelog", "http://example.com/log"),
    ("tags", "review"), ("tags", [None]), ("requires", []),
    ("requires", {"speckit_version": None}),
    ("requires", {"integrations": "copilot"}),
    ("requires", {"integrations": {"any": "copilot"}}),
    ("requires", {"integrations": {"any": [None]}}),
    ("requires", {"integrations": {"unknown": ["copilot"]}}),
    ("sha256", "<script>"), ("sha256", 123), ("license", []),
])
def test_invalid_metadata_fails_before_replacing_existing_output(catalog, field, value):
    data, path, docs = catalog
    generator.generate(path, docs)
    original = (docs / "_generated/workflow-directory.md").read_bytes()
    data["workflows"]["sample"][field] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        generator.generate(path, docs)
    assert (docs / "_generated/workflow-directory.md").read_bytes() == original
    assert (docs / "community/workflows/sample.md").is_file()


@pytest.mark.parametrize("content", [
    "{", "[]", '{"schema_version":"2.0","workflows":{}}',
    '{"schema_version":"1.0","workflows":[]}',
    '{"schema_version":"1.0","workflows":{},"workflows":{}}',
    '{"schema_version":"1.0","workflows":{"../escape":{}}}',
    '{"schema_version":"1.0","workflows":{"team.setup":{}}}',
])
def test_invalid_catalog_cli_reports_failure_without_output(tmp_path, content):
    path = tmp_path / "catalog.json"
    path.write_text(content, encoding="utf-8")
    docs = tmp_path / "docs"
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--catalog", str(path), "--docs", str(docs)],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 1
    assert "Workflow documentation generation failed:" in result.stderr
    assert not docs.exists()


@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\r"])
def test_multiline_untrusted_metadata_is_literal_text(catalog, line_break):
    data, path, docs = catalog
    payload = f'<script>alert("x")</script>{line_break}{line_break}[injected](javascript:alert%281%29) & |'
    entry = data["workflows"]["sample"]
    entry.update(name=payload, description=payload, author=payload, version=payload,
                 license=payload, tags=[payload], created_at=payload, updated_at=payload)
    entry["requires"] = {"speckit_version": payload, "integrations": {"any": [payload]}}
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    for generated in (docs / "_generated/workflow-directory.md", docs / "community/workflows/sample.md"):
        source = generated.read_text(encoding="utf-8")
        assert payload not in source
        assert generator.escape_metadata(payload) in source
    parsed = DirectoryParser()
    parsed.feed((docs / "_generated/workflow-directory.md").read_text(encoding="utf-8"))
    assert parsed.scripts == ["../assets/workflow-catalog.js"]
    assert json.loads(parsed.entries[0]["data-workflow-tags"]) == [payload]
    assert json.loads(parsed.entries[0]["data-workflow-integrations"]) == [payload]
    if shutil.which("docfx") is None:
        pytest.skip("DocFX is required to verify rendered Markdown")
    (docs / "community/workflows.md").write_text(
        "# Community Workflows\n\n[!INCLUDE [Directory](../_generated/workflow-directory.md)]\n",
        encoding="utf-8",
    )
    config = {"build": {"content": [{"files": ["community/**.md"]}],
                        "dest": "_site", "template": ["default", "modern"]}}
    (docs / "docfx.json").write_text(json.dumps(config), encoding="utf-8")
    result = subprocess.run(
        [shutil.which("docfx"), "docfx.json", "--logLevel", "Error"],
        cwd=docs, capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for page in ("community/workflows.html", "community/workflows/sample.html"):
        rendered = (docs / "_site" / page).read_text(encoding="utf-8")
        parsed = DirectoryParser()
        parsed.feed(rendered)
        assert not any(link.startswith("javascript:") for link in parsed.links)
        assert "[injected](javascript:alert%281%29)" in rendered


def test_stars_are_build_only_deduplicated_and_include_true_zero(catalog, monkeypatch):
    data, path, docs = catalog
    other = copy.deepcopy(data["workflows"]["sample"])
    other.update(id="other", repository="https://github.com/EXAMPLE/workflows.git")
    data["workflows"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    original = path.read_bytes()
    calls = []

    def fetch(request, timeout):
        calls.append(request)
        assert timeout == 10
        return io.BytesIO(b'{"stargazers_count":0}')

    monkeypatch.setattr(generator, "urlopen", fetch)
    monkeypatch.setenv("GH_TOKEN", "test-token")
    generator.generate(path, docs, fetch_stars=True)
    assert len(calls) == 1
    assert calls[0].full_url == "https://api.github.com/repos/example/workflows"
    assert calls[0].get_header("Authorization") == "Bearer test-token"
    listing = (docs / "_generated/workflow-directory.md").read_text(encoding="utf-8")
    assert listing.count('aria-label="0 GitHub repository stars"') == 2
    assert ".git/stargazers" not in listing
    for workflow_id in data["workflows"]:
        assert "<dt>Repository stars</dt><dd>0</dd>" in (
            docs / f"community/workflows/{workflow_id}.md"
        ).read_text(encoding="utf-8")
    assert path.read_bytes() == original


@pytest.mark.parametrize("response", [
    b"invalid JSON", b"[]", b"{}", b'{"stargazers_count":true}',
    b'{"stargazers_count":-1}', b'{"stargazers_count":"12"}',
    TimeoutError("GitHub timed out"), IncompleteRead(b'{"stargazers_count":', 10),
])
def test_star_failures_warn_and_render_unavailable(catalog, monkeypatch, capsys, response):
    _, path, docs = catalog

    def fetch(*args, **kwargs):
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(response)

    monkeypatch.setattr(generator, "urlopen", fetch)
    assert generator.generate(path, docs, fetch_stars=True) == 1
    assert "Warning: stars unavailable for example/workflows:" in capsys.readouterr().err
    assert "Stars unavailable" in (docs / "_generated/workflow-directory.md").read_text(encoding="utf-8")
    assert "<dt>Repository stars</dt><dd>Unavailable</dd>" in (
        docs / "community/workflows/sample.md"
    ).read_text(encoding="utf-8")


def test_only_github_receives_token_and_offline_generation_makes_no_requests(catalog, monkeypatch, capsys):
    data, path, docs = catalog
    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.setattr(generator, "urlopen", lambda *args, **kwargs: pytest.fail("Unexpected API request"))
    generator.generate(path, docs)
    data["workflows"]["sample"]["repository"] = "https://example.com/workflows"
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs, fetch_stars=True)
    assert "not a GitHub repository URL" in capsys.readouterr().err


def test_stars_without_token_are_available(catalog, monkeypatch):
    _, path, docs = catalog
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def fetch(request, timeout):
        assert request.get_header("Authorization") is None
        return io.BytesIO(b'{"stargazers_count":1234}')

    monkeypatch.setattr(generator, "urlopen", fetch)
    generator.generate(path, docs, fetch_stars=True)
    assert 'aria-label="1,234 GitHub repository stars"' in (
        docs / "_generated/workflow-directory.md"
    ).read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required to exercise directory controls")
def test_search_integration_tag_sort_empty_state_url_and_reset(catalog):
    data, path, docs = catalog
    other = copy.deepcopy(data["workflows"]["sample"])
    other.update(id="other", name="Another Workflow", tags=["design"])
    other["requires"]["integrations"]["any"] = ["gemini"]
    data["workflows"]["other"] = other
    path.write_text(json.dumps(data), encoding="utf-8")
    generator.generate(path, docs)
    parsed = DirectoryParser()
    parsed.feed((docs / "_generated/workflow-directory.md").read_text(encoding="utf-8"))
    result = subprocess.run(
        [shutil.which("node"), "-e", r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const entries = input.entries.map((attrs) => ({
  hidden: false,
  dataset: {
    workflowSearch: attrs["data-workflow-search"],
    workflowIntegrations: attrs["data-workflow-integrations"],
    workflowTags: attrs["data-workflow-tags"],
  },
}));
const fields = Object.fromEntries(["q", "tag", "integration", "sort"].map((key) => [key, {value: ""}]));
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
  "[data-workflow-controls]": form, ".workflow-results": list,
  "[data-workflow-status]": status, "[data-workflow-empty]": empty,
};
let current = new URL("https://example.com/community/workflows.html?q=REVIEW&integration=claude&tag=planning&sort=za&keep=1");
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
assert.equal(status.textContent, "1 of 2 workflows");
fields.q.value = "missing";
handlers.input();
assert.equal(visible().length, 0);
assert.equal(empty.hidden, false);
handlers.reset();
assert.equal(visible().length, 2);
assert.equal(empty.hidden, true);
assert.equal(list.children[0].dataset.workflowIntegrations, '["gemini"]');
assert.equal(current.search, "?keep=1");
fields.sort.value = "za";
handlers.change();
assert.equal(list.children[0].dataset.workflowIntegrations, '["copilot", "claude"]');
fields.integration.value = "gemini";
handlers.change();
assert.equal(visible().length, 1);
fields.tag.value = "planning";
handlers.change();
assert.equal(visible().length, 0);
handlers.reset();
fields.q.value = "Sample Contributor";
let prevented = false;
handlers.submit({preventDefault: () => { prevented = true; }});
assert.equal(prevented, true);
assert.equal(visible().length, 1);
"""],
        input=json.dumps({
            "entries": parsed.entries,
            "script": (ROOT / "docs/assets/workflow-catalog.js").read_text(encoding="utf-8"),
        }),
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_catalog_updates_trigger_generation_in_existing_normal_and_weekly_deployment():
    workflow = yaml.safe_load((ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8"))
    assert "workflows/catalog.community.json" in workflow[True]["push"]["paths"]
    assert workflow[True]["schedule"] == [{"cron": "17 4 * * 1"}]
    assert workflow["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    assert workflow["jobs"]["build"]["if"] == "github.repository == 'github/spec-kit'"
    steps = workflow["jobs"]["build"]["steps"]
    generation = next(index for index, step in enumerate(steps)
                      if step.get("run") == "python3 docs/generate_workflows.py --fetch-stars")
    assert steps[generation]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    build = next(index for index, step in enumerate(steps) if "docfx docfx.json" in step.get("run", ""))
    assert generation < build
    assert all("if" not in step for step in steps)
    config = json.loads((ROOT / "docs/docfx.json").read_text(encoding="utf-8"))
    assert "community/workflows/*.md" in config["build"]["content"][0]["files"]
    assert "assets/**" in config["build"]["resource"][0]["files"]
    page = (ROOT / "docs/community/workflows.md").read_text(encoding="utf-8")
    assert "[!INCLUDE [Community workflow directory](../_generated/workflow-directory.md)]" in page
    assert "| Workflow |" not in page
    publishing = (ROOT / "docs/workflows/publishing.md").read_text(encoding="utf-8")
    assert "Do not\nmaintain a separate Markdown listing" in publishing
    assert "There is no workflow-definition submission issue form" in publishing
