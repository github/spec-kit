"""Executable step catalog directory, source trust, rendering, and controls."""

import copy
import json
import os
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest
import yaml

from docs import generate_workflow_steps as generator


ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "docs/generate_workflow_steps.py"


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
        "id": "sample", "name": "Sample Step", "description": "Review a specification",
        "author": "Contributor", "version": "1.2.3",
        "repository": "https://github.com/example/steps",
        "documentation": "https://github.com/example/steps/blob/v1.2.3/README.md",
        "changelog": "https://github.com/example/steps/blob/v1.2.3/CHANGELOG.md",
        "download_url": "https://example.com/v1.2.3/package.zip",
        "step_yml_url": "https://example.com/v1.2.3/step.yml",
        "init_url": "https://example.com/v1.2.3/__init__.py",
        "extra_files": {"data/settings.yml": "https://example.com/v1.2.3/data/settings.yml"},
        "sha256": {"step.yml": "a" * 64, "__init__.py": "b" * 64, "data/settings.yml": "c" * 64},
        "requires": {"speckit_version": ">=1.0.0"}, "license": "MIT", "tags": ["review", "planning"],
    }
    data = {"schema_version": "1.0", "steps": {"sample": entry}}
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return data, path, tmp_path / "docs"


def save(data, path):
    path.write_text(json.dumps(data), encoding="utf-8")


def listing(docs):
    return (docs / "_generated/workflow-step-directory.md").read_text(encoding="utf-8")


def detail(docs, step_id="sample"):
    return (docs / f"community/workflow-steps/{step_id}.md").read_text(encoding="utf-8")


def test_real_catalog_remains_unchanged_and_every_package_has_a_static_detail(tmp_path, monkeypatch):
    path = ROOT / "workflows/step-catalog.community.json"
    original = path.read_bytes()
    entries = json.loads(original)["steps"]
    monkeypatch.setattr(generator.shared, "urlopen", lambda *a, **k: pytest.fail("Offline generation must not fetch"))
    assert generator.generate(path, tmp_path) == len(entries)
    parsed = DirectoryParser()
    parsed.feed(listing(tmp_path))
    assert len(parsed.entries) == len(entries)
    assert parsed.links == [f"workflow-steps/{entry['id']}.md" for entry in generator.load_steps(path)]
    assert all("hidden" not in entry for entry in parsed.entries)
    for step_id, entry in entries.items():
        page = detail(tmp_path, step_id)
        assert generator.escape(entry["name"]) in page
        assert generator.escape(entry["download_url"]) in page
        for name, value in generator.package_files(entry).items():
            assert f'href="{value}"' in page
            assert entry["sha256"][name] in page
        assert "discovery-only" in page
        assert "import-time Python with your privileges" in page
        assert "not enforced" in page
        assert "does not\nresolve or install" in page
        assert "not a workflow definition" in page
        assert "not accept or verify an archive digest" in page
        assert "A later <code>--from</code> command downloads again" in page
        assert "If digests differ, stop and do not install" in page
        assert "individual catalog-downloaded files, not the archive" in page
    assert path.read_bytes() == original


def test_import_warning_covers_workflow_update_before_any_update_check(catalog):
    _, path, docs = catalog
    generator.generate(path, docs)
    page = detail(docs)
    assert (
        "Later <code>specify workflow add</code>, <code>update</code>, "
        "<code>run</code>, and <code>resume</code>"
    ) in page
    assert "before checking for workflow updates" in page
    for relative in (
        "community/workflow-steps.md",
        "workflow-steps/publishing.md",
        "workflow-steps/developing.md",
        "workflow-steps/cli.md",
    ):
        source = (ROOT / "docs" / relative).read_text(encoding="utf-8")
        assert "`update`" in source or "`workflow update`" in source


def test_deterministic_case_insensitive_sort_with_original_label_and_id_ties(catalog):
    data, path, docs = catalog
    entry = data["steps"]["sample"]
    entry.update(name="same", tags=["review", "Review"])
    for step_id, name in (("other", "Same"), ("another", "Same"), ("alpha", "Alpha")):
        data["steps"][step_id] = {**copy.deepcopy(entry), "id": step_id, "name": name}
    save(data, path)
    results = []
    for seed in ("1", "2"):
        output = docs / seed
        result = subprocess.run(
            [sys.executable, str(GENERATOR), "--catalog", str(path), "--docs", str(output)],
            capture_output=True, text=True, timeout=30, check=False,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        assert result.returncode == 0, result.stderr
        results.append(listing(output))
    assert results[0] == results[1]
    parsed = DirectoryParser()
    parsed.feed(results[0])
    assert parsed.links == [f"workflow-steps/{key}.md" for key in ("alpha", "another", "other", "sample")]
    assert results[0].index('value="Review"') < results[0].index('value="review"')
    del data["steps"]["other"]
    save(data, path)
    generator.generate(path, docs / "1")
    assert not (docs / "1/community/workflow-steps/other.md").exists()


def test_optional_metadata_missing_digests_and_legacy_file_urls_are_explicit(catalog):
    data, path, docs = catalog
    entry = data["steps"]["sample"]
    entry["url"] = entry.pop("step_yml_url")
    for key in ("repository", "documentation", "changelog", "download_url", "init_url",
                "requires", "tags", "license", "sha256"):
        del entry[key]
    save(data, path)
    generator.generate(path, docs, fetch_stars=True)
    page = detail(docs)
    assert 'href="https://example.com/v1.2.3/__init__.py"' in page
    assert "Source repository: Not provided" in page
    assert "Author documentation: Not provided" in page
    assert "Changelog: Not provided" in page
    assert "No release archive URL or archive digest" in page
    assert "<dt>Declared Spec Kit compatibility</dt><dd>Not specified</dd>" in page
    assert "<dt>Repository stars</dt><dd>Unavailable</dd>" in page
    assert "No per-file SHA-256 digests are listed" in page
    assert "Obtain and verify integrity digests" in page
    assert "exact-version catalog installs require complete per-file digests" in page
    data["steps"] = {}
    save(data, path)
    assert generator.generate(path, docs) == 0
    assert "0 step types" in listing(docs)
    assert not (docs / "community/workflow-steps/sample.md").exists()


@pytest.mark.parametrize(("field", "value"), [
    ("id", "../escape"), ("name", None), ("author", ""), ("version", 1),
    ("repository", "https://user:secret@example.com/repo"),
    ("download_url", "javascript:alert(1)"), ("documentation", "https://example.com/\nx"),
    ("init_url", "http://example.com/__init__.py"), ("step_yml_url", None),
    ("extra_files", []), ("extra_files", {"../escape": "https://example.com/file"}),
    ("extra_files", {"STEP.yml": "https://example.com/file"}),
    ("extra_files", {"__init__.py/extra": "https://example.com/file"}),
    ("extra_files", {"data": "https://example.com/file", "DATA/file": "https://example.com/other"}),
    ("extra_files", {"a/.GIT/config": "https://example.com/file"}),
    ("extra_files", {"a\\b": "https://example.com/file"}),
    ("extra_files", {"/absolute": "https://example.com/file"}),
    ("extra_files", {"data": "javascript:alert(1)"}),
    ("tags", "review"), ("tags", [None]), ("requires", []),
    ("requires", {"speckit_version": None}), ("sha256", "a" * 64),
    ("sha256", {}), ("sha256", {"step.yml": "not a hash"}), ("license", []),
])
def test_invalid_metadata_fails_without_replacing_output(catalog, field, value):
    data, path, docs = catalog
    generator.generate(path, docs)
    original = listing(docs)
    original_detail = detail(docs)
    data["steps"]["sample"][field] = value
    save(data, path)
    with pytest.raises(ValueError):
        generator.generate(path, docs)
    assert listing(docs) == original
    assert detail(docs) == original_detail


@pytest.mark.parametrize("content", [
    "{", "[]", '{"schema_version":"2.0","steps":{}}',
    '{"schema_version":"1.0","steps":[]}', '{"schema_version":"1.0","steps":{"a":[]}}',
    '{"schema_version":"1.0","steps":{},"steps":{}}',
    '{"schema_version":"1.0","steps":{"../escape":{}}}',
])
def test_cli_invalid_catalog_has_clear_failure_and_no_output(tmp_path, content):
    path = tmp_path / "catalog.json"
    path.write_text(content, encoding="utf-8")
    output = tmp_path / "docs"
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--catalog", str(path), "--docs", str(output)],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 1
    assert "Workflow step documentation generation failed:" in result.stderr
    assert not output.exists()


@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\r"])
def test_multiline_metadata_survives_actual_docfx_as_literal_text(catalog, line_break):
    data, path, docs = catalog
    payload = f'<script>alert("x")</script>{line_break}{line_break}[injected](javascript:alert%281%29) & |'
    entry = data["steps"]["sample"]
    for key in ("name", "description", "author", "version", "license", "created_at", "updated_at"):
        entry[key] = payload
    entry.update(tags=[payload], requires={"speckit_version": payload})
    save(data, path)
    generator.generate(path, docs)
    for source in (listing(docs), detail(docs)):
        assert payload not in source
        assert generator.escape(payload) in source
    parsed = DirectoryParser()
    parsed.feed(listing(docs))
    assert parsed.scripts == ["../assets/workflow-step-catalog.js"]
    assert json.loads(parsed.entries[0]["data-step-tags"]) == [payload]
    if shutil.which("docfx") is None:
        pytest.skip("DocFX is required to verify rendered Markdown")
    (docs / "community/workflow-steps.md").write_text(
        "# Community Step Types\n\n[!INCLUDE [Directory](../_generated/workflow-step-directory.md)]\n",
        encoding="utf-8",
    )
    (docs / "docfx.json").write_text(json.dumps({"build": {
        "content": [{"files": ["community/**.md"]}], "dest": "_site", "template": ["default", "modern"],
    }}), encoding="utf-8")
    result = subprocess.run(
        [shutil.which("docfx"), "docfx.json", "--logLevel", "Error"], cwd=docs,
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for page in ("community/workflow-steps.html", "community/workflow-steps/sample.html"):
        rendered = (docs / "_site" / page).read_text(encoding="utf-8")
        parsed = DirectoryParser()
        parsed.feed(rendered)
        assert not any(link.startswith("javascript:") for link in parsed.links)
        assert "[injected](javascript:alert%281%29)" in rendered


def test_uses_existing_safe_build_time_star_lookup_without_modifying_catalog(catalog, monkeypatch):
    data, path, docs = catalog
    original = path.read_bytes()
    calls = []

    def stars(entries):
        calls.append(entries)
        return {entries[0]["repository"]: 0}

    monkeypatch.setattr(generator.shared, "repository_stars", stars)
    generator.generate(path, docs)
    assert not calls
    generator.generate(path, docs, fetch_stars=True)
    assert calls == [[data["steps"]["sample"]]]
    assert 'aria-label="0 GitHub repository stars"' in listing(docs)
    assert "<dt>Repository stars</dt><dd>0</dd>" in detail(docs)
    assert path.read_bytes() == original


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required to exercise controls")
def test_search_tag_sort_empty_state_url_submit_and_reset(catalog):
    data, path, docs = catalog
    data["steps"]["other"] = {**copy.deepcopy(data["steps"]["sample"]),
                              "id": "other", "name": "Another Step", "tags": ["design"]}
    save(data, path)
    generator.generate(path, docs)
    parsed = DirectoryParser()
    parsed.feed(listing(docs))
    result = subprocess.run([shutil.which("node"), "-e", r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const entries = input.entries.map((attrs) => ({
  hidden: false, dataset: {stepSearch: attrs["data-step-search"], stepTags: attrs["data-step-tags"]},
}));
const fields = Object.fromEntries(["q", "tag", "sort"].map((key) => [key, {value: ""}]));
const handlers = {};
const form = {hidden: true, elements: {namedItem: (name) => fields[name]},
  addEventListener: (event, handler) => {handlers[event] = handler;}};
const list = {children: [...entries], append: (entry) => {
  list.children.splice(list.children.indexOf(entry), 1); list.children.push(entry);
}};
const status = {}, empty = {};
const elements = {"[data-step-controls]": form, ".workflow-results": list,
  "[data-step-status]": status, "[data-step-empty]": empty};
let current = new URL("https://example.com/spec-kit/community/workflow-steps.html?q=REVIEW&tag=planning&sort=za&keep=1");
vm.runInNewContext(input.script, {
  document: {querySelector: () => ({querySelector: (key) => elements[key]})},
  window: {location: current, history: {replaceState: (_state, _title, url) => {current = url;}}},
  URL, URLSearchParams,
});
const visible = () => list.children.filter((entry) => !entry.hidden);
assert.equal(form.hidden, false);
assert.equal(visible().length, 1);
assert.equal(status.textContent, "1 of 2 step types");
fields.q.value = "missing"; handlers.input();
assert.equal(visible().length, 0); assert.equal(empty.hidden, false);
handlers.reset();
assert.equal(visible().length, 2); assert.equal(empty.hidden, true);
assert.equal(list.children[0].dataset.stepTags, '["design"]');
assert.equal(current.search, "?keep=1");
fields.sort.value = "za"; handlers.change();
assert.equal(list.children[0].dataset.stepTags, '["review", "planning"]');
fields.tag.value = "design"; handlers.change(); assert.equal(visible().length, 1);
fields.q.value = "Sample Contributor"; handlers.input(); assert.equal(visible().length, 0);
handlers.reset(); fields.q.value = "Sample Contributor";
let prevented = false;
handlers.submit({preventDefault: () => {prevented = true;}});
assert.equal(prevented, true); assert.equal(visible().length, 1);
"""], input=json.dumps({
        "entries": parsed.entries,
        "script": (ROOT / "docs/assets/workflow-step-catalog.js").read_text(encoding="utf-8"),
    }), capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_catalog_only_deployment_and_canonical_guidance():
    workflow = yaml.safe_load((ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8"))
    assert "workflows/step-catalog.community.json" in workflow[True]["push"]["paths"]
    assert workflow[True]["schedule"] == [{"cron": "17 4 * * 1"}]
    steps = workflow["jobs"]["build"]["steps"]
    generation = next(index for index, step in enumerate(steps)
                      if step.get("run") == "python3 docs/generate_workflow_steps.py --fetch-stars")
    assert steps[generation]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert generation < next(index for index, step in enumerate(steps)
                             if "docfx docfx.json" in step.get("run", ""))
    config = json.loads((ROOT / "docs/docfx.json").read_text(encoding="utf-8"))
    assert "community/workflow-steps/*.md" in config["build"]["content"][0]["files"]
    page = (ROOT / "docs/community/workflow-steps.md").read_text(encoding="utf-8")
    assert "[!INCLUDE [Community workflow step directory](../_generated/workflow-step-directory.md)]" in page
    assert "| Step type |" not in page
    publishing = (ROOT / "docs/workflow-steps/publishing.md").read_text(encoding="utf-8")
    for heading in ("Package Contract", "Submission Contract", "Prepare a Submission", "Automated Metadata Validation"):
        assert f"## {heading}" in publishing
    assert "Do not maintain a\nseparate Markdown listing" in publishing
    decision = (ROOT / "docs/workflow-steps/decision.md").read_text(encoding="utf-8")
    for guidance in ("Markus Wondrak", ">=0.11.0", ">=1.1.0", "TYPESAFE_API_KEY", "laya[onnx]",
                     "api_key_env", "outbound HTTPS", "spec-kit-decision-step contributors"):
        assert guidance in decision
