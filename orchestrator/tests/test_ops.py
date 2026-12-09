"""sdlc doctor and sdlc backup."""

from __future__ import annotations

import json
import sqlite3

import pytest

from sdlc_orchestrator import cli, ops
from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.server import add_token
from sdlc_orchestrator.store import Store


@pytest.fixture
def env(project):
    store = Store.for_project(project)
    engine = Orchestrator(store)
    pid = engine.ensure_project(project)
    engine.release_stage(pid, "requirements", "ana")
    engine.add_task(pid, "R1", "requirements", stage="requirements")
    yield engine, pid, project
    store.close()


def _by_name(report):
    return {c["check"]: c for c in report["checks"]}


def test_doctor_reports_each_area_and_what_to_do(env):
    engine, pid, project = env
    checks = _by_name(ops.doctor(engine, project, pid, specify_bin="definitely-not-installed"))
    assert checks["database"]["status"] == "ok" and checks["audit chain"]["status"] == "ok"
    assert checks["spec kit"]["status"] == "error"
    assert checks["spec kit bridge"]["status"] == "warn" and checks["spec kit bridge"]["fix"] == "sdlc install-bridge"
    assert checks["api tokens"]["status"] == "warn"
    add_token(project, "ana", "admin")
    assert _by_name(ops.doctor(engine, project, pid))["api tokens"]["status"] == "ok"


def test_doctor_finds_tampering_loose_secrets_and_bad_config(env):
    engine, pid, project = env
    engine.db.execute("UPDATE audit_log SET actor = 'mallory' WHERE seq = 1")
    secrets = project / ".specify" / "orchestrator" / "secrets"
    secrets.mkdir()
    (secrets / "prod.env").write_text("X=1\n")
    (secrets / "prod.env").chmod(0o644)
    (project / ".specify" / "orchestrator" / "quality.toml").write_text("[checks.unit]\nkind = 'nope'\n")
    report = ops.doctor(engine, project, pid)
    checks = _by_name(report)
    assert checks["audit chain"]["status"] == "error" and "seq 1" in checks["audit chain"]["detail"]
    assert checks["secrets"]["status"] == "error" and "prod.env" in checks["secrets"]["detail"]
    assert checks["configuration"]["status"] == "error" and "quality.toml" in checks["configuration"]["detail"]
    assert report["status"] == "error" and report["all_passed"] is False


def test_doctor_cli_exits_3_on_errors(env, capsys):
    engine, pid, project = env
    engine.db.execute("UPDATE audit_log SET actor = 'mallory' WHERE seq = 1")
    assert cli.main(["doctor", "--project", str(project)]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_backup_is_consistent_private_and_never_overwrites(env, tmp_path, capsys):
    engine, pid, project = env
    target = tmp_path / "backups" / "state-1.db"
    assert cli.main(["backup", "--to", str(target), "--project", str(project)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["integrity"] == "ok" and out["schema_version"] > 0 and len(out["sha256"]) == 64
    assert target.stat().st_mode & 0o077 == 0
    copy = sqlite3.connect(str(target))
    assert copy.execute("SELECT external_ref FROM task").fetchall() == [("R1",)]
    copy.close()
    restored = Orchestrator(Store(target))                       # a backup is a working state database
    assert restored.verify_audit() is None
    restored.store.close()
    assert cli.main(["backup", "--to", str(target), "--project", str(project)]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "file_exists"


def test_doctor_runs_before_the_project_is_registered(project, capsys):
    assert cli.main(["doctor", "--project", str(project)]) in (0, 3)   # 3 only if specify is off PATH here
    checks = _by_name(json.loads(capsys.readouterr().out))
    assert checks["project"]["status"] == "warn" and checks["project"]["fix"].startswith("sdlc init")
    assert checks["database"]["status"] == "ok"
