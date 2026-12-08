from __future__ import annotations

import json

import pytest

from sdlc_orchestrator import cli
from sdlc_orchestrator.delivery import DeliveryConfigError, ci, parse
from sdlc_orchestrator.delivery.secrets import command_env, redact
from sdlc_orchestrator.domain import OrchestratorError

from dtools import cmd

D = {"deploy": "deploy.sh"}


def test_defaults_protect_prod_and_chain_promotion():
    cfg = parse({"environments": {"dev": D, "test": D, "staging": D, "prod": D}})
    e = cfg.environments
    assert [(n, e[n].requires, e[n].approval, e[n].protected, e[n].approve_migrations) for n in e] == [
        ("dev", None, False, False, False), ("test", "dev", False, False, False),
        ("staging", "test", True, False, True), ("prod", "staging", True, True, True)]
    skip = parse({"environments": {"dev": D, "prod": {**D, "requires": ""}}}).environments["prod"]
    assert skip.requires is None and skip.protected          # explicit "" opts out of promotion, not protection


@pytest.mark.parametrize("envs,problem", [
    ({"qa": D}, "environments are dev, test, staging, prod"),
    ({"prod": {**D, "protected": False}}, "prod is always protected"),
    ({"test": {**D, "requires": "prod"}}, "earlier environment"),
    ({"dev": {}}, "deploy is required"),
    ({"dev": {**D, "secrets": ["db_url"]}}, "UPPER_CASE names"),
    ({"dev": {**D, "config": {"SDLC_ENV": "x"}}}, "not start with SDLC_"),
    ({"dev": {**D, "config": {"A": "1"}, "secrets": ["A"]}}, "both config and secret"),
    ({"dev": {**D, "migrations": "db"}}, "needs a 'migrate' command"),
    ({"dev": {**D, "migrations": "../x", "migrate": "m"}}, "relative path inside the project"),
    ({"dev": {**D, "infra": ["ok\ninjected: true"]}}, "control characters"),
    ({"dev": {**D, "colour": 1}}, "unknown field"),
    ({"test": {**D, "requires": "staging"}}, "earlier environment"),
    ({"staging": {**D, "requires": "dev"}}, "'dev' is not configured"),
])
def test_config_problems(envs, problem):
    with pytest.raises(DeliveryConfigError) as err:
        parse({"environments": envs})
    assert any(problem in p for p in err.value.problems), err.value.problems


def test_command_env_never_leaks_other_environments(monkeypatch):
    monkeypatch.setenv("SDLC_PROD_DATABASE_URL", "prod")
    monkeypatch.setenv("SDLC_DEV_TOKEN", "dev")
    monkeypatch.setenv("SDLC_SPECIFY_BIN", "kept")             # not an environment-scoped variable
    env = command_env({"LOG_LEVEL": "info"}, {"TOKEN": "t0k3n"}, {"SDLC_ENV": "dev"})
    assert "SDLC_PROD_DATABASE_URL" not in env and "SDLC_DEV_TOKEN" not in env
    assert (env["SDLC_SPECIFY_BIN"], env["TOKEN"], env["LOG_LEVEL"]) == ("kept", "t0k3n", "info")
    assert redact("token=t0k3n short=ab", ["t0k3n", "ab"]) == "token=*** short=ab"


def test_ci_pipeline_needs_an_install_command_and_runs_the_build():
    with pytest.raises(OrchestratorError) as err:
        ci.render(parse({}), [])
    assert err.value.code == "ci_install_missing"
    cfg = parse({"build": {"command": "make"}, "ci": {"install": "pip install sdlc", "branches": ["main", "rel"]}})
    text = ci.render(cfg, ["reports/unit.xml"])
    assert text.startswith(ci.MARKER) and 'branches: ["main", "rel"]' in text
    assert 'sdlc build --version "${{ github.sha }}" --actor ci' in text and "reports/unit.xml" in text
    assert "permissions:\n  contents: read" in text and "sdlc deploy" not in text
    assert "sdlc quality run --actor ci" in ci.render(parse({"ci": {"install": "pip install sdlc"}}), [])


def test_ci_never_overwrites_a_hand_written_workflow(project):
    path = project / ci.WORKFLOW
    path.parent.mkdir(parents=True)
    path.write_text("name: mine\n")
    with pytest.raises(OrchestratorError) as err:
        ci.write(project, "x")
    assert err.value.code == "ci_file_exists" and path.read_text() == "name: mine\n"
    ci.write(project, ci.MARKER + "\nv1\n", force=True)
    ci.write(project, ci.MARKER + "\nv2\n")                    # generated: regenerating is fine
    assert path.read_text().endswith("v2\n")


def _cli(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_cli_build_deploy_rollback_flow(dp, capsys):
    p = ("--project", str(dp.root))
    dp.store.close()
    manifest = dp.root / ".specify" / "orchestrator" / "environments.toml"
    manifest.write_text(f'''
[build]
command = {json.dumps(cmd("build"))}
artifact = "dist/app.tar"
checks = []

[environments.dev]
deploy = {json.dumps(cmd("deploy"))}
rollback = {json.dumps(cmd("rollback"))}
health = {json.dumps(cmd("health"))}
health_interval = 0

[ci]
install = "pip install sdlc"
''', encoding="utf-8")
    assert _cli(capsys, "env", "sync", "--actor", "ana", *p)[1]["added"] == ["dev"]
    _cli(capsys, "release", "implementation", "--actor", "ana", "--exception", "setup", *p)
    dp.behave(build=1)
    code, out = _cli(capsys, "build", "--version", "1.0.0", "--actor", "ci", *p)
    assert code == 3 and out["status"] == "failed"
    dp.behave()
    for version in ("1.0.0", "1.1.0"):
        assert _cli(capsys, "build", "--version", version, "--actor", "ci", *p)[0] == 0
        code, req = _cli(capsys, "deploy", "request", "dev", "--version", version, "--actor", "ana", *p)
        assert req["status"] == "approved"
        code, out = _cli(capsys, "deploy", "execute", "--actor", "deployer", *p)
        assert code == 0 and out["status"] == "succeeded"
    code, out = _cli(capsys, "deploy", "execute", "--actor", "deployer", *p)
    assert out == {"executed": None}
    code, out = _cli(capsys, "deploy", "approve", "x", *p)
    assert code == 2 and out["error"]["code"] == "missing_actor"
    code, out = _cli(capsys, "rollback", "dev", "--reason", "bad", "--actor", "ops", *p)
    assert code == 0 and out["version"] == "1.0.0"
    code, out = _cli(capsys, "env", "list", *p)
    assert out["environments"][0]["current"]["version"] == "1.0.0"
    code, out = _cli(capsys, "ci", "generate", *p)
    assert code == 0 and (dp.root / out["path"]).exists()


def test_cli_reports_bad_environments_file(project, capsys):
    cli.main(["init", "--project", str(project)])
    capsys.readouterr()
    (project / ".specify" / "orchestrator" / "environments.toml").write_text('[environments.qa]\ndeploy="x"\n')
    code, out = _cli(capsys, "env", "sync", "--project", str(project))
    assert code == 2 and out["error"]["code"] == "invalid_environments_config"
