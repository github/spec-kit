from __future__ import annotations

import os

import pytest

from sdlc_orchestrator.delivery import service as d
from sdlc_orchestrator.delivery.secrets import SECRETS_DIR
from sdlc_orchestrator.domain import OrchestratorError

from dtools import cmd, env_block


def _code(fn):
    with pytest.raises(OrchestratorError) as err:
        fn()
    return err.value.code


def _secret(dp, env, text, mode=0o600):
    folder = dp.root / SECRETS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{env}.env"
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


# -- builds ---------------------------------------------------------------------

def test_build_records_artifact_hash_and_refuses_duplicate_versions(dp):
    dp.configure(dev=env_block())
    b = dp.build("1.0.0")
    assert b["status"] == "passed" and len(b["artifact_sha256"]) == 64 and b["checks"] == []
    assert _code(lambda: dp.build("1.0.0")) == "build_exists"
    assert _code(lambda: dp.build("../evil")) == "invalid_version"
    assert dp.events("build.recorded")[-1]["data"]["version"] == "1.0.0"


def test_build_commands_do_not_see_scoped_secrets(dp, monkeypatch):
    monkeypatch.setenv("SDLC_PROD_DATABASE_URL", "prod-secret")
    dp.configure(dev=env_block())
    assert dp.build("1.0.0")["status"] == "passed"
    assert [c["scoped"] for c in dp.calls() if c["step"] == "build"] == [[]]


@pytest.mark.parametrize("behaviour,problem", [
    ({"build": 2}, "build exited 2"),
    ({"write_artifact": False}, "artifact dist/app.tar was not produced"),
])
def test_failed_builds_say_why(dp, behaviour, problem):
    dp.configure(dev=env_block())
    dp.behave(**behaviour)
    b = dp.build("1.0.0")
    assert b["status"] == "failed" and problem in b["problem"]


def test_a_stale_artifact_is_not_evidence_of_a_build(dp):
    dp.configure(dev=env_block())
    dp.build("1.0.0")
    dp.behave(write_artifact=False)
    assert "was not rewritten by this build" in dp.build("1.0.1")["problem"]


def test_build_runs_its_quality_checks_and_fails_if_one_fails(dp):
    from sdlc_orchestrator.quality import parse_manifest
    from sdlc_orchestrator.quality import service as q
    q.sync_checks(dp.engine, parse_manifest({"checks": {"lint": {
        "kind": "static_analysis", "stage": "unit_testing", "format": "exit_code", "command": cmd("lint")}}}))
    dp.configure(dev=env_block(), build={"command": cmd("build"), "artifact": "dist/app.tar"})   # all required
    dp.behave(lint=1)
    b = dp.build("1.0.0")
    assert b["status"] == "failed" and b["problem"] == "quality check(s) did not pass: lint"
    assert b["checks"][0]["status"] == "failed"
    dp.behave(lint=0)
    assert dp.build("1.0.0")["status"] == "passed"           # a failed version can be rebuilt


def test_build_needs_build_config(dp):
    assert _code(lambda: d.build(dp.engine, dp.root, dp.pid, None, "1", actor="ci")) == "build_not_configured"


# -- requests: the checks before anything runs ------------------------------------

@pytest.fixture
def staged(dp):
    """dev, test (needs dev), staging (needs test, approval) and prod; all stages released."""
    dp.release("implementation", "integration_testing", "staging_uat", "production")
    dp.configure(dev=env_block(config={"LOG_LEVEL": "debug"}), test=env_block(), staging=env_block(),
                 prod=env_block(secrets=["DATABASE_URL"]))
    dp.build("1.0.0")
    return dp


def test_promotion_order_is_enforced(staged):
    assert _code(lambda: staged.request("test", "1.0.0")) == "promotion_required"
    staged.ship("dev", "1.0.0")
    assert staged.request("test", "1.0.0")["status"] == "approved"


@pytest.mark.parametrize("setup,env,code", [
    (lambda dp: None, "dev", "build_not_found"),
    (lambda dp: dp.behave(build=1) or dp.build("2.0.0"), "dev", "build_failed"),
    (lambda dp: dp.build("2.0.0"), "nowhere", "environment_not_found"),
])
def test_request_refusals(staged, setup, env, code):
    setup(staged)
    assert _code(lambda: staged.request(env, "2.0.0")) == code


def test_release_gate_applies_to_deployments(dp):
    dp.configure(dev=env_block())
    dp.build("1.0.0")
    assert _code(lambda: dp.request("dev", "1.0.0")) == "stage_not_released"


def test_one_open_deployment_per_environment(staged):
    staged.request("dev", "1.0.0")
    assert _code(lambda: staged.request("dev", "1.0.0")) == "deployment_pending"


def test_prod_needs_confirmation_a_clean_commit_secrets_and_a_second_person(staged, monkeypatch):
    for env in ("dev", "test", "staging"):
        staged.ship(env, "1.0.0")
    assert _code(lambda: staged.request("prod", "1.0.0")) == "confirmation_required"
    assert _code(lambda: staged.request("prod", "1.0.0", confirm="prod")) == "build_not_versioned"
    staged.git_commit()
    staged.build("1.1.0")
    for env in ("dev", "test", "staging"):
        staged.ship(env, "1.1.0")
    assert _code(lambda: staged.request("prod", "1.1.0", confirm="prod")) == "secrets_missing"
    monkeypatch.setenv("DATABASE_URL", "postgres://wrong-env")              # a bare variable never counts
    assert _code(lambda: staged.request("prod", "1.1.0", confirm="prod")) == "secrets_missing"
    monkeypatch.setenv("SDLC_PROD_DATABASE_URL", "postgres://prod-secret-value")
    req = staged.request("prod", "1.1.0", confirm="prod", actor="dev-lead")
    assert req["status"] == "awaiting_approval"
    assert _code(lambda: d.decide(staged.engine, staged.pid, req["deployment"], "dev-lead", approve=True)) \
        == "separation_of_duties"
    d.decide(staged.engine, staged.pid, req["deployment"], "release-manager", approve=True)
    result = staged.execute()
    assert result["status"] == "succeeded"
    [call] = [c for c in staged.calls("deploy") if c["SDLC_ENV"] == "prod"]
    assert call["DATABASE_URL"] == "postgres://prod-secret-value" and call["scoped"] == []
    log = (staged.root / result["log_path"]).read_text()
    assert "prod-secret-value" not in log and "connecting to ***" in log      # redacted


def test_rejection_needs_a_comment_and_stops_the_deployment(staged):
    staged.ship("dev", "1.0.0")
    staged.ship("test", "1.0.0")
    req = staged.request("staging", "1.0.0")
    assert req["status"] == "awaiting_approval"
    assert _code(lambda: d.decide(staged.engine, staged.pid, req["deployment"], "qa", approve=False)) \
        == "comment_required"
    d.decide(staged.engine, staged.pid, req["deployment"], "qa", approve=False, comment="UAT not signed off")
    assert staged.execute() is None
    assert _code(lambda: staged.execute(req["deployment"])) == "not_approved"


def test_secrets_file_must_be_private_and_scoped(staged):
    _secret(staged, "prod", "DATABASE_URL='postgres://from-file'\n", mode=0o644)
    from sdlc_orchestrator.delivery.secrets import resolve
    if os.name != "nt":
        assert _code(lambda: resolve(staged.root, "prod", ["DATABASE_URL"])) == "insecure_secrets_file"
    _secret(staged, "prod", "# comment\nDATABASE_URL='postgres://from-file'\n")
    assert resolve(staged.root, "prod", ["DATABASE_URL"]) == ({"DATABASE_URL": "postgres://from-file"}, [])
    assert resolve(staged.root, "staging", ["DATABASE_URL"]) == ({}, ["DATABASE_URL"])


def test_commands_get_their_environments_config_and_version(staged, monkeypatch):
    monkeypatch.setenv("SDLC_PROD_DATABASE_URL", "leak?")
    staged.ship("dev", "1.0.0")
    [call] = staged.calls("deploy")
    assert (call["SDLC_ENV"], call["SDLC_VERSION"], call["LOG_LEVEL"]) == ("dev", "1.0.0", "debug")
    assert call["SDLC_ARTIFACT"] == "dist/app.tar" and call["scoped"] == [] and call["DATABASE_URL"] is None


# -- execution: migrations, health, rollback -------------------------------------

@pytest.fixture
def migrating(dp):
    dp.release("implementation", "integration_testing")
    (dp.root / "migrations").mkdir()
    (dp.root / "migrations" / "001_users.sql").write_text("create table users();")
    dp.configure(dev=env_block(), test=env_block(migrate=cmd("migrate"), migrate_check=cmd("migrate_check"),
                                                  migrations="migrations", approve_migrations=True))
    dp.build("1.0.0")
    dp.ship("dev", "1.0.0")
    return dp


def test_migrations_are_planned_checked_approved_and_recorded(migrating):
    req = migrating.request("test", "1.0.0")
    assert req["plan"]["pending_migrations"] == ["001_users.sql"] and req["status"] == "awaiting_approval"
    d.decide(migrating.engine, migrating.pid, req["deployment"], "dba", approve=True)
    result = migrating.execute()
    assert result["status"] == "succeeded" and result["migrations_applied"] == ["001_users.sql"]
    assert [c["step"] for c in migrating.calls() if c["SDLC_ENV"] == "test"] == [
        "migrate_check", "migrate", "deploy", "health"]
    migrating.build("1.0.1")
    migrating.ship("dev", "1.0.1")
    again = migrating.request("test", "1.0.1")
    assert again["plan"]["pending_migrations"] == [] and again["status"] == "approved"   # nothing to approve


def _approved_test_deployment(migrating):
    req = migrating.request("test", "1.0.0")
    d.decide(migrating.engine, migrating.pid, req["deployment"], "dba", approve=True)
    return req


@pytest.mark.parametrize("tamper,expected", [
    (lambda dp: (dp.root / "migrations" / "001_users.sql").write_text("drop table users;"), "migrations changed"),
    (lambda dp: (dp.root / "migrations" / "002_sneaky.sql").write_text("grant all;"), "migrations changed"),
    (lambda dp: (dp.root / "dist" / "app.tar").write_text("swapped"), "artifact dist/app.tar is not the one built"),
    (lambda dp: dp.configure(dev=env_block(), test=env_block(
        migrate=cmd("migrate"), migrate_check=cmd("migrate_check"), migrations="migrations",
        approve_migrations=True, config={"LOG_LEVEL": "trace"})), "environment configuration changed"),
])
def test_what_was_approved_is_what_runs(migrating, tamper, expected):
    """Audit finding: content changed after approval is refused before any step runs."""
    _approved_test_deployment(migrating)
    tamper(migrating)
    result = migrating.execute()
    assert result["status"] == "failed" and expected in result["problem"]
    assert result["problem"].startswith("refused before any step ran")
    assert [c for c in migrating.calls() if c["SDLC_ENV"] == "test"] == []
    assert migrating.engine._all("SELECT name FROM migration_applied WHERE environment = 'test'") == []


def test_applied_migrations_record_the_approved_hash(migrating):
    import hashlib
    _approved_test_deployment(migrating)
    assert migrating.execute()["status"] == "succeeded"
    (row,) = migrating.engine._all("SELECT name, sha256 FROM migration_applied WHERE environment = 'test'")
    assert row["sha256"] == hashlib.sha256(b"create table users();").hexdigest()


def test_changed_infra_after_request_is_refused(dp):
    dp.release("implementation")
    (dp.root / "infra").mkdir()
    (dp.root / "infra" / "main.tf").write_text("resource {}")
    dp.configure(dev=env_block(infra=["infra"]))
    dp.build("1.0.0")
    dp.request("dev", "1.0.0")
    (dp.root / "infra" / "main.tf").write_text("resource { changed }")
    result = dp.execute()
    assert result["status"] == "failed" and "infrastructure files changed" in result["problem"]


def test_editing_an_applied_migration_is_refused(migrating):
    migrating.ship("test", "1.0.0")
    (migrating.root / "migrations" / "001_users.sql").write_text("drop table users;")
    migrating.build("1.0.1")
    migrating.ship("dev", "1.0.1")
    assert _code(lambda: migrating.request("test", "1.0.1")) == "migration_modified"


def test_failed_compatibility_check_stops_before_anything_changes(migrating):
    migrating.behave(migrate_check=1)
    result = migrating.ship("test", "1.0.0")
    assert result["status"] == "failed" and result["problem"].startswith("backward-compatibility check failed")
    assert [c["step"] for c in migrating.calls() if c["SDLC_ENV"] == "test"] == ["migrate_check"]


def test_failed_health_rolls_back_to_the_last_good_version(staged):
    staged.ship("dev", "1.0.0")
    staged.build("1.1.0")
    staged.behave(health=[0, 1, 1, 1, 0])        # 1.0.0 healthy; 1.1.0 fails 3 times; rollback healthy
    result = staged.ship("dev", "1.1.0")
    assert result["status"] == "rolled_back" and result["rolled_back_to"] == "1.0.0"
    assert "health check failed after 3 attempt(s)" in result["problem"]
    [rb] = staged.calls("rollback")
    assert (rb["SDLC_VERSION"], rb["SDLC_ROLLBACK_FROM"]) == ("1.0.0", "1.1.0")
    assert d.current(staged.engine, staged.pid, "dev")["version"] == "1.0.0"
    assert staged.sleeps == [0, 0]                # waits between the 3 attempts; rollback healthy at once
    assert staged.events("deployment.rolled_back")[-1]["data"]["rolled_back_to"] == "1.0.0"


def test_failed_first_deployment_cannot_roll_back(staged):
    staged.behave(deploy=1)
    result = staged.ship("dev", "1.0.0")
    assert result["status"] == "failed" and "not rolled back (no earlier good version)" in result["problem"]
    assert d.current(staged.engine, staged.pid, "dev") is None


def test_health_retries_recover_without_rollback(staged):
    staged.behave(health=[1, 0])
    assert staged.ship("dev", "1.0.0")["status"] == "succeeded"
    assert staged.calls("rollback") == []


def test_failed_rollback_is_reported_loudly(staged):
    staged.ship("dev", "1.0.0")
    staged.build("1.1.0")
    staged.behave(deploy=[0, 1], rollback=1)
    result = staged.ship("dev", "1.1.0")
    assert result["status"] == "failed" and "automatic rollback to 1.0.0 also failed" in result["problem"]


def test_manual_rollback_needs_a_reason_and_confirmation_for_prod(staged):
    staged.ship("dev", "1.0.0")
    staged.build("1.1.0")
    staged.ship("dev", "1.1.0")
    assert _code(lambda: d.rollback(staged.engine, staged.root, staged.pid, "dev", actor="ops", reason="")) \
        == "reason_required"
    assert _code(lambda: d.rollback(staged.engine, staged.root, staged.pid, "prod", actor="ops", reason="x")) \
        == "confirmation_required"
    r = d.rollback(staged.engine, staged.root, staged.pid, "dev", actor="ops", reason="login broken",
                   sleep=lambda s: None)
    assert (r["status"], r["version"], r["kind"]) == ("succeeded", "1.0.0", "rollback")
    assert d.current(staged.engine, staged.pid, "dev")["version"] == "1.0.0"
    assert staged.events("deployment.rollback_requested")[-1]["data"]["reason"] == "login broken"


def test_rollback_reports_migrations_it_does_not_revert(migrating):
    migrating.ship("test", "1.0.0")
    (migrating.root / "migrations" / "002_orders.sql").write_text("create table orders();")
    migrating.build("1.1.0")
    migrating.ship("dev", "1.1.0")
    migrating.ship("test", "1.1.0")
    r = d.rollback(migrating.engine, migrating.root, migrating.pid, "test", actor="ops", reason="bad release",
                   sleep=lambda s: None)
    assert r["status"] == "succeeded" and r["migrations_not_reverted"] == ["002_orders.sql"]


def test_interrupted_deployments_are_recovered_as_failed(staged):
    req = staged.request("dev", "1.0.0")
    staged.engine.db.execute("UPDATE deployment SET status = 'running' WHERE id = ?", (req["deployment"],))
    assert d.recover(staged.engine, staged.pid, "ops") == [req["deployment"]]
    [dep] = d.deployments(staged.engine, staged.pid, environment="dev")
    assert dep["status"] == "failed" and dep["problem"].startswith("interrupted")


def test_cancel_only_before_it_runs(staged):
    req = staged.request("dev", "1.0.0")
    d.cancel(staged.engine, staged.pid, req["deployment"], "ops", "wrong build")
    assert _code(lambda: d.cancel(staged.engine, staged.pid, req["deployment"], "ops", "x")) == "not_cancellable"
    assert staged.request("dev", "1.0.0")["status"] == "approved"          # no longer pending


# -- environments: config versions, provisioning, health, report ---------------

def test_config_changes_are_versioned_and_audited(dp):
    out = dp.configure(dev=env_block(config={"LOG_LEVEL": "debug"}))
    assert out["added"] == ["dev"] and out["versions"] == {"dev": 1}
    assert dp.configure(dev=env_block(config={"LOG_LEVEL": "debug"}))["versions"] == {"dev": 1}
    out = dp.configure(dev=env_block(config={"LOG_LEVEL": "info"}))
    assert out["changed"] == ["dev"] and out["versions"] == {"dev": 2}
    assert dp.events("env.config_changed")[-1]["data"]["changed"] == ["config"]
    assert dp.configure()["removed"] == ["dev"]


def test_deployment_records_config_version_and_infra_hash(dp):
    dp.release("implementation")
    (dp.root / "infra").mkdir()
    (dp.root / "infra" / "main.tf").write_text("resource {}")
    dp.configure(dev=env_block(infra=["infra"]))
    dp.build("1.0.0")
    first = dp.request("dev", "1.0.0")
    dp.execute()
    (dp.root / "infra" / "main.tf").write_text("resource { changed }")
    dp.build("1.0.1")
    second = dp.request("dev", "1.0.1")
    rows = {r["id"]: r for r in d.deployments(dp.engine, dp.pid)}
    assert rows[first["deployment"]]["config_version"] == 1
    assert rows[first["deployment"]]["infra_hash"] != rows[second["deployment"]]["infra_hash"]


def test_provision_and_health_monitoring(staged):
    assert _code(lambda: d.provision(staged.engine, staged.root, staged.pid, "dev", actor="ops")) \
        == "no_provision_command"
    staged.configure(dev=env_block(provision=cmd("provision")))
    assert d.provision(staged.engine, staged.root, staged.pid, "dev", actor="ops")["ok"] is True
    assert staged.events("env.provisioned")[-1]["data"]["environment"] == "dev"
    staged.behave(health=1)
    assert d.check_health(staged.engine, staged.root, staged.pid, ["dev"]) == [
        {"environment": "dev", "healthy": False, "detail": "health exited 1"}]
    d.check_health(staged.engine, staged.root, staged.pid, ["dev"])
    staged.behave(health=0)
    d.check_health(staged.engine, staged.root, staged.pid, ["dev"])
    assert [e["data"]["healthy"] for e in staged.events("env.health_changed")] == [False, True]   # changes only


def test_report_shows_state_without_secret_values(staged, monkeypatch):
    monkeypatch.setenv("SDLC_PROD_DATABASE_URL", "super-secret-value")
    staged.ship("dev", "1.0.0")
    rep = {r["environment"]: r for r in d.report(staged.engine, staged.root, staged.pid)}
    assert list(rep) == ["dev", "test", "staging", "prod"]
    assert rep["dev"]["current"]["version"] == "1.0.0" and rep["dev"]["health"]["healthy"] is True
    assert rep["prod"]["protected"] and rep["prod"]["secrets"] == [{"name": "DATABASE_URL", "present": True}]
    assert rep["staging"]["requires"] == "test" and rep["prod"]["requires"] == "staging"
    assert "super-secret-value" not in repr(rep)
