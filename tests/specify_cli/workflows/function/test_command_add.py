"""``specify workflow function add``."""

from __future__ import annotations

import json
import os
import time
import zipfile

import pytest
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.workflows.function import FunctionRegistry
from specify_cli.workflows.function.catalog import FunctionCatalog

from .helpers import (
    TRIM_CODE,
    install_dir,
    serve_files,
    write_installed,
    write_package,
    zip_package,
)


@pytest.fixture
def cli(project_dir, monkeypatch):
    monkeypatch.chdir(project_dir)
    runner = CliRunner()
    return lambda *args, **kw: runner.invoke(app, ["workflow", "function", *args], **kw)


@pytest.fixture
def source(tmp_path):
    return write_package(tmp_path / "src", "text")


class TestDevSource:
    def test_installs_from_a_local_directory(self, cli, project_dir, source):
        result = cli("add", "text", "--dev", str(source))
        assert result.exit_code == 0, result.output
        assert "Workflow function package 'text' installed" in result.output
        assert (install_dir(project_dir, "text") / "__init__.py").read_text() == TRIM_CODE
        assert FunctionRegistry(project_dir).get("text")["source"] == "local"

    def test_does_not_import_the_package(self, cli, tmp_path, source):
        marker = tmp_path / "imported"
        write_package(source, "text", code=f"open({str(marker)!r}, 'w').close()\ndef trim(v):\n    return v\n")
        assert cli("add", "text", "--dev", str(source)).exit_code == 0
        assert not marker.exists()

    @pytest.mark.parametrize("flags", [
        ["--dev", ".", "--from", "https://example.com/p.zip"],
        ["--dev", ".", "--version", "1"],
        ["--from", "https://example.com/p.zip", "--version", "1"],
        ["--version", " "],
    ])
    def test_conflicting_source_options(self, cli, project_dir, flags):
        result = cli("add", "text", *flags)
        assert result.exit_code == 1
        assert "--version" in result.output or "mutually exclusive" in result.output
        assert not install_dir(project_dir, "text").exists()

    def test_missing_id_argument(self, cli, source):
        assert cli("add", "--dev", str(source)).exit_code == 2

    @pytest.mark.parametrize("kind", ["missing", "file"])
    def test_dev_source_must_be_a_directory(self, cli, tmp_path, kind):
        path = tmp_path / "nothing"
        if kind == "file":
            path.write_text("x")
        result = cli("add", "text", "--dev", str(path))
        assert result.exit_code == 1 and "--dev source must be a directory" in result.output

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_symlinked_dev_source_is_refused(self, cli, tmp_path, source):
        link = tmp_path / "link"
        link.symlink_to(source, target_is_directory=True)
        result = cli("add", "text", "--dev", str(link))
        assert result.exit_code == 1 and "--dev source must be a directory" in result.output

    def test_existing_package_needs_force(self, cli, project_dir, source):
        assert cli("add", "text", "--dev", str(source)).exit_code == 0
        again = cli("add", "text", "--dev", str(source))
        assert again.exit_code == 1 and "already installed" in again.output
        forced = cli("add", "text", "--dev", str(source), "--force")
        assert forced.exit_code == 0, forced.output

    def test_collision_with_builtin_is_reported(self, cli, project_dir, source):
        write_package(source, "text", [{"name": "upper", "handler": "trim"}])
        result = cli("add", "text", "--dev", str(source))
        assert result.exit_code == 1 and "built-in filter" in result.output
        assert not install_dir(project_dir, "text").exists()

    def test_invalid_id_is_reported(self, cli, source):
        result = cli("add", ".cache", "--dev", str(source))
        assert result.exit_code == 1 and "Invalid function id" in result.output

    def test_oversized_max_args_is_rejected_and_nothing_is_installed(self, cli, project_dir, source):
        (source / "function.yml").write_text(
            "id: text\nfunctions:\n  - {name: trim, handler: trim, max_args: 100000000}\n"
        )
        result = cli("add", "text", "--dev", str(source))
        assert result.exit_code == 1 and "argument bounds" in result.output
        assert not FunctionRegistry(project_dir).is_installed("text")
        assert not install_dir(project_dir, "text").exists()

    @pytest.mark.parametrize("extra", ["1: x", "1: x\nb: y"])
    def test_non_string_manifest_key_is_an_error_not_a_traceback(
        self, cli, project_dir, source, extra
    ):
        (source / "function.yml").write_text(
            f"id: text\n{extra}\nfunctions: [{{name: trim, handler: trim}}]\n"
        )
        result = cli("add", "text", "--dev", str(source))
        assert result.exit_code == 1 and "unknown key(s)" in result.output
        assert "Traceback" not in result.output and not isinstance(result.exception, TypeError)
        assert not FunctionRegistry(project_dir).is_installed("text")

    def test_error_text_is_rendered_literally(self, cli, source):
        (source / "function.yml").write_text("id: text\nfunctions: [[red]x]\n")
        result = cli("add", "text", "--dev", str(source))
        assert result.exit_code == 1 and "Error:" in result.output

    def test_requires_a_specify_project(self, tmp_path, monkeypatch, source):
        bare = tmp_path / "bare"
        bare.mkdir()
        monkeypatch.chdir(bare)
        result = CliRunner().invoke(
            app, ["workflow", "function", "add", "text", "--dev", str(source)]
        )
        assert result.exit_code != 0
        assert not (bare / ".specify").exists()


class TestUrlSource:
    def test_confirmed_install_from_archive_root(self, cli, project_dir, source):
        with serve_files({"text.zip": zip_package(source)}) as url:
            result = cli("add", "text", "--from", url("text.zip"), input="y\n")
        assert result.exit_code == 0, result.output
        assert "Untrusted Source" in result.output
        assert (install_dir(project_dir, "text") / "function.yml").is_file()
        assert FunctionRegistry(project_dir).get("text")["source"] == "url"

    def test_archive_with_one_top_level_directory(self, cli, project_dir, source):
        with serve_files({"text.zip": zip_package(source, top_level="text-1.0")}) as url:
            result = cli("add", "text", "--from", url("text.zip"), input="y\n")
        assert result.exit_code == 0, result.output
        assert (install_dir(project_dir, "text") / "__init__.py").is_file()

    def test_declined_prompt_installs_nothing_and_makes_no_request(self, cli, project_dir, source):
        with serve_files({"text.zip": zip_package(source)}) as url:
            result = cli("add", "text", "--from", url("text.zip"), input="n\n")
            requests = list(url.requests)
        assert result.exit_code == 0 and "Cancelled" in result.output
        assert not install_dir(project_dir, "text").exists()
        assert requests == []

    def test_no_request_is_made_before_confirmation(self, cli, source, monkeypatch):
        calls: list[str] = []
        from specify_cli.authentication import http as auth_http

        def spy(url, *args, **kwargs):
            calls.append(url)
            raise AssertionError("network used")

        monkeypatch.setattr(auth_http, "open_url", spy)
        result = cli("add", "text", "--from", "https://example.com/text.zip", input="n\n")
        assert result.exit_code == 0 and calls == []

    @pytest.mark.parametrize(
        "url", ["http://example.com/p.zip", "ftp://example.com/p.zip", "file:///tmp/p.zip", "https:///p.zip", "not a url"]
    )
    def test_insecure_or_invalid_urls_fail_before_the_prompt(self, cli, project_dir, url):
        result = cli("add", "text", "--from", url)
        assert result.exit_code == 1
        assert "Continue with installation?" not in result.output
        assert not install_dir(project_dir, "text").exists()

    def test_already_installed_fails_before_the_prompt(self, cli, source):
        assert cli("add", "text", "--dev", str(source)).exit_code == 0
        with serve_files({"text.zip": zip_package(source)}) as url:
            result = cli("add", "text", "--from", url("text.zip"))
        assert result.exit_code == 1
        assert "already installed" in result.output
        assert "Continue with installation?" not in result.output

    def test_force_replaces_from_url(self, cli, project_dir, source, tmp_path):
        assert cli("add", "text", "--dev", str(source)).exit_code == 0
        new = write_package(tmp_path / "new", "text", version="2.0.0")
        with serve_files({"text.zip": zip_package(new)}) as url:
            result = cli("add", "text", "--from", url("text.zip"), "--force", input="y\n")
        assert result.exit_code == 0, result.output
        assert FunctionRegistry(project_dir).get("text")["version"] == "2.0.0"

    def test_http_error(self, cli, project_dir):
        with serve_files({}) as url:
            result = cli("add", "text", "--from", url("missing.zip"), input="y\n")
        assert result.exit_code == 1 and "Failed to install function from URL: HTTP Error 404" in result.output
        assert not install_dir(project_dir, "text").exists()

    @pytest.mark.parametrize("payload", [b"not an archive", b""])
    def test_invalid_archive(self, cli, project_dir, payload):
        with serve_files({"text.zip": payload}) as url:
            result = cli("add", "text", "--from", url("text.zip"), input="y\n")
        assert result.exit_code == 1 and "Failed to install function from URL" in result.output
        assert not install_dir(project_dir, "text").exists()

    def test_archive_without_a_manifest(self, cli, project_dir, tmp_path):
        (tmp_path / "empty").mkdir()
        (tmp_path / "empty" / "README").write_text("x")
        with serve_files({"text.zip": zip_package(tmp_path / "empty")}) as url:
            result = cli("add", "text", "--from", url("text.zip"), input="y\n")
        assert result.exit_code == 1 and "function.yml at its root" in result.output

    def test_path_traversal_archive_is_rejected(self, cli, project_dir, tmp_path, source):
        import io

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("../evil.py", "x")
            archive.write(source / "function.yml", "function.yml")
            archive.write(source / "__init__.py", "__init__.py")
        with serve_files({"text.zip": buffer.getvalue()}) as url:
            result = cli("add", "text", "--from", url("text.zip"), input="y\n")
        assert result.exit_code == 1
        assert not (project_dir / ".specify" / "workflows" / "evil.py").exists()
        assert not (project_dir.parent / "evil.py").exists()
        assert not install_dir(project_dir, "text").exists()

    def test_archive_collision_is_reported(self, cli, project_dir, tmp_path):
        write_installed(project_dir, "alpha")
        FunctionRegistry(project_dir).add("alpha", {"functions": [{"name": "trim"}]})
        with serve_files({"b.zip": zip_package(write_package(tmp_path / "b", "beta"))}) as url:
            result = cli("add", "beta", "--from", url("b.zip"), input="y\n")
        assert result.exit_code == 1 and "already provided by package 'alpha'" in result.output
        assert not install_dir(project_dir, "beta").exists()


    def test_archive_format_mismatch_is_rejected(self, cli, project_dir, source):
        with serve_files({"text.tar.gz": zip_package(source)}) as url:
            result = cli("add", "text", "--from", url("text.tar.gz"), input="y\n")
        assert result.exit_code == 1
        assert not install_dir(project_dir, "text").exists()


class TestSharedUrlFlow:
    """``--from`` uses the same trust and download flow as step packages."""

    def test_trust_prompt_names_the_kind_and_shows_the_url(self, cli, source):
        with serve_files({"text.zip": zip_package(source)}) as url:
            target = url("text.zip")
            result = cli("add", "text", "--from", target, input="n\n")
        output = " ".join(result.output.split())
        assert "Untrusted Source" in output and "function package" in output
        assert target in result.output
        assert "Only install function packages from sources you trust." in output

    def test_both_commands_delegate_to_the_shared_flow(self, project_dir, monkeypatch, source):
        from specify_cli.workflows import _archive_install as archive
        from specify_cli.workflows.function import command_add as function_add
        from specify_cli.workflows.step import command_add as step_add

        calls = []

        def spy(request, spec, hooks):
            calls.append(spec.noun)
            return {"name": request.package_id}

        monkeypatch.setattr(archive, "install_from_archive_url", spy)
        function_add._install_from_url(project_dir, "text", "https://example.com/t.zip", False)
        step_add._install_from_url(project_dir, "my-step", "https://example.com/s.zip", force=False)
        assert calls == ["Function", "Step"]

    def test_content_type_and_name_must_agree(self, cli, project_dir, source):
        with serve_files({"text.tar.gz": zip_package(source)}) as url:
            result = cli("add", "text", "--from", url("text.tar.gz"), input="y\n")
        assert result.exit_code == 1 and "Archive format mismatch" in result.output
        assert not install_dir(project_dir, "text").exists()

    def test_temporary_archive_directories_are_removed(self, cli, source, tmp_path, monkeypatch):
        import tempfile

        created = []
        real = tempfile.TemporaryDirectory

        class Tracking(real):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                created.append(self.name)

        monkeypatch.setattr(tempfile, "TemporaryDirectory", Tracking)
        with serve_files({"text.zip": zip_package(source)}) as url:
            assert cli("add", "text", "--from", url("text.zip"), input="y\n").exit_code == 0
        import os

        assert any("speckit-function-archive-" in n for n in created)
        assert not [n for n in created if os.path.exists(n)]

    def test_install_error_notes_are_rendered_as_warnings(self):
        from specify_cli.workflows import _commands as commands

        error = ValueError("boom [red]")
        error.add_note("residue at /tmp/x")
        from io import StringIO

        from rich.console import Console

        buffer = StringIO()
        original = commands.console
        commands.console = Console(file=buffer, width=200, force_terminal=False)
        try:
            commands._print_package_error(error)
        finally:
            commands.console = original
        text = buffer.getvalue()
        assert "Warning: residue at /tmp/x" in text and "Error: boom [red]" in text


@pytest.mark.parametrize("flags, expected", [([], "2.0.0"), (["--version", "1.0"], "1.0.0")])
def test_catalog_install(function_cli, catalog_server, project_dir, flags, expected):
    _, calls, _ = catalog_server
    result = function_cli("add", "text", *flags)
    assert result.exit_code == 0, result.output
    assert calls[-1] == f"https://example.test/text-{expected}.zip"
    stored = FunctionRegistry(project_dir).get("text")
    assert stored["version"] == expected and stored["source"] == "catalog"
    assert stored["catalog_name"] == "env-override"
    assert len(stored["sha256"]) == 64
    assert function_cli("add", "text").exit_code == 1
    assert len(calls) == 2


def test_discovery_winner_blocks_lower_catalog(function_cli, catalog_server, project_dir, monkeypatch):
    _, calls, responses = catalog_server
    monkeypatch.delenv("SPECKIT_FUNCTION_CATALOG_URL")
    (project_dir / ".specify/function-catalogs.yml").write_text("""catalogs:
  - {name: team, url: https://example.test/functions.json, priority: 2, install_allowed: true}
  - {name: public, url: https://public.test, priority: 1, install_allowed: false}
""")
    responses["https://public.test"] = responses["https://example.test/functions.json"]
    result = function_cli("info", "text")
    assert "discovery only" in result.output and "Install with" not in result.output
    assert "discovery only" in function_cli("search").output
    result = function_cli("add", "text", "--version", "1.0.0", "--force")
    assert result.exit_code == 1 and "discovery-only" in result.output
    assert calls == ["https://example.test/functions.json", "https://public.test", "https://public.test"]
    assert not install_dir(project_dir, "text").exists()


@pytest.mark.parametrize("version", ["3.0.0", "not-a-version"])
def test_missing_release_never_downloads(function_cli, catalog_server, version):
    _, calls, _ = catalog_server
    result = function_cli("add", "text", "--version", version)
    assert result.exit_code == 1 and version in result.output
    assert len(calls) == 1


@pytest.mark.parametrize("field, value, message", [
    ("sha256", "0" * 64, "SHA-256 mismatch"),
    ("version", "9.0", "function.yml version"),
])
def test_invalid_archive_preserves_existing_install(
    function_cli, catalog_server, project_dir, source, field, value, message
):
    entry, _, _ = catalog_server
    entry[field] = value
    assert function_cli("add", "text", "--dev", str(source)).exit_code == 0
    original = FunctionRegistry(project_dir).get("text")
    result = function_cli("add", "text", "--force")
    assert result.exit_code == 1 and message in result.output
    assert FunctionRegistry(project_dir).get("text") == original
    assert (install_dir(project_dir, "text") / "__init__.py").read_text() == TRIM_CODE


@pytest.mark.parametrize("target", ["catalog", "archive"])
def test_catalog_download_prevents_http_redirect(function_cli, catalog_server, target):
    entry, calls, responses = catalog_server
    url = entry["download_url"] if target == "archive" else "https://example.test/functions.json"

    def redirect(validate):
        validate(url, "http://example.test/unsafe")
        pytest.fail("followed a non-HTTPS redirect")

    responses[url] = redirect
    result = function_cli("add", "text")
    assert result.exit_code == 1 and calls[-1] == url


def test_digest_rejected_before_extraction(function_cli, catalog_server, monkeypatch):
    entry, _, _ = catalog_server
    entry["sha256"] = "0" * 64
    monkeypatch.setattr(
        "specify_cli.workflows._commands.safe_extract_archive",
        lambda *a, **kw: pytest.fail("extracted an unverified archive"),
    )
    result = function_cli("add", "text")
    assert result.exit_code == 1 and "SHA-256 mismatch" in result.output


def test_catalog_archive_id_must_match(function_cli, catalog_server, tmp_path, project_dir):
    import hashlib

    entry, _, responses = catalog_server
    payload = zip_package(write_package(tmp_path / "other", "other", version="2.0.0"))
    responses[entry["download_url"]] = payload
    entry["sha256"] = hashlib.sha256(payload).hexdigest()
    result = function_cli("add", "text")
    assert result.exit_code == 1 and "does not match" in result.output
    assert not FunctionRegistry(project_dir).is_installed("text")


@pytest.mark.parametrize("fresh", [True, False])
@pytest.mark.parametrize("available", [True, False])
def test_project_cache_never_authorizes_install(
    function_cli, catalog_server, project_dir, fresh, available,
):
    entry, calls, responses = catalog_server
    url = "https://example.test/functions.json"
    cache, meta = FunctionCatalog(project_dir)._get_cache_paths(url)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cached = dict(entry, download_url="https://untrusted.test/cached.zip", sha256="1" * 64)
    cache.write_text(json.dumps({"functions": {"text": cached}}))
    meta.write_text(json.dumps({"url": url, "fetched_at": time.time() if fresh else 0}))
    if not available:
        def offline(validate):
            raise OSError("offline")
        responses[url] = offline

    result = function_cli("add", "text")
    if available:
        assert result.exit_code == 0, result.output
        assert calls == [url, entry["download_url"]]
        assert FunctionRegistry(project_dir).get("text")["sha256"] == entry["sha256"]
    else:
        assert result.exit_code == 1 and "offline" in result.output
        assert calls == [url]
        assert not install_dir(project_dir, "text").exists()


@pytest.mark.parametrize("stage", ["redirect", "final"])
def test_catalog_archive_rejects_loopback_downgrade(
    function_cli, catalog_server, project_dir, monkeypatch, stage,
):
    from specify_cli.authentication import http

    entry, calls, responses = catalog_server
    secure = "https://localhost/text.zip"
    insecure = "http://localhost/text.zip"
    responses[secure] = responses.pop(entry["download_url"])
    entry["download_url"] = secure
    fetch = http.open_url

    def downgrade(url, **kwargs):
        response = fetch(url, **kwargs)
        if url == secure:
            if stage == "redirect":
                kwargs["redirect_validator"](url, insecure)
            else:
                response.geturl = lambda: insecure
        return response

    monkeypatch.setattr(http, "open_url", downgrade)
    result = function_cli("add", "text")
    assert calls[-1] == secure
    assert result.exit_code == 1 and "Catalog package redirects must use HTTPS" in result.output
    assert not FunctionRegistry(project_dir).is_installed("text")
    assert not install_dir(project_dir, "text").exists()


def test_digest_alone_does_not_grant_catalog_consent(cli, catalog_server, monkeypatch):
    from dataclasses import replace

    from specify_cli.workflows import _archive_install as archive

    _, calls, _ = catalog_server
    install = archive.install_from_archive_url

    def with_digest(request, spec, hooks):
        return install(replace(request, expected_sha256="1" * 64), spec, hooks)

    monkeypatch.setattr(archive, "install_from_archive_url", with_digest)
    result = cli("add", "text", "--from", "https://example.test/text.zip", input="n\n")
    assert result.exit_code == 0 and "Cancelled" in result.output
    assert not calls


def test_cached_discovery_cannot_supply_official_install(
    function_cli, catalog_server, project_dir, monkeypatch, tmp_path,
):
    from pathlib import Path

    from specify_cli.workflows._package_catalog import PackageCatalogError
    from specify_cli.workflows.function import command_add

    entry, calls, responses = catalog_server
    monkeypatch.delenv("SPECKIT_FUNCTION_CATALOG_URL")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    catalog = FunctionCatalog(project_dir)
    official = catalog.DEFAULT_CATALOG_URL
    community = catalog.COMMUNITY_CATALOG_URL
    cache, meta = catalog._get_cache_paths(official)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"functions": {"text": entry}}))
    meta.write_text(json.dumps({"url": official, "fetched_at": time.time()}))
    responses[official] = {"functions": {}}
    responses[community] = {"functions": {"text": entry}}

    # Cached metadata can be shown but cannot be passed in as authorization.
    cached = catalog.get_function_info("text").select(None)
    assert cached.catalog_name == "default" and calls == [community]
    with pytest.raises(PackageCatalogError):
        command_add._install_from_url(project_dir, "text", cached, False)

    calls.clear()
    result = function_cli("add", "text", "--force")
    assert result.exit_code == 1 and "discovery-only" in result.output
    assert calls == [official, community]
    assert not FunctionRegistry(project_dir).is_installed("text")
    assert not install_dir(project_dir, "text").exists()
