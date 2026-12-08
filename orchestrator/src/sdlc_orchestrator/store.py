"""Durable orchestrator state in SQLite.

Phase 1 stores artifact versions and execution reports. Later phases add
tasks, executions and the outbox to the same database through numbered
migrations. SQLite keeps a single-project install dependency-free; the
repository functions are the seam for a PostgreSQL backend later.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

from .ports import ArtifactRef, ExecutionReport

DEFAULT_DB = Path(".specify") / "orchestrator" / "state.db"

_MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE artifact_version (
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL,
        feature TEXT,
        kind TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size INTEGER NOT NULL,
        seen_at TEXT NOT NULL,
        removed_at TEXT
    );
    CREATE INDEX artifact_version_path ON artifact_version(path, id);
    CREATE TABLE execution_report (
        run_id TEXT NOT NULL,
        step_id TEXT NOT NULL,
        event TEXT NOT NULL,
        task_id TEXT NOT NULL,
        reported_at TEXT NOT NULL,
        resumed INTEGER NOT NULL,
        evidence_json TEXT NOT NULL,
        ingested_at TEXT NOT NULL,
        PRIMARY KEY (run_id, step_id, event)
    );
    """,
    # 2: orchestration engine (Phase 2)
    """
    CREATE TABLE project (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        root TEXT NOT NULL UNIQUE,
        provider TEXT NOT NULL,
        state TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE stage_release (
        project_id TEXT NOT NULL REFERENCES project(id),
        stage TEXT NOT NULL,
        released_at TEXT NOT NULL,
        released_by TEXT NOT NULL,
        exception_reason TEXT,
        PRIMARY KEY (project_id, stage)
    );
    CREATE TABLE task (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES project(id),
        stage TEXT NOT NULL,
        external_ref TEXT NOT NULL,
        title TEXT NOT NULL,
        state TEXT NOT NULL,
        priority TEXT,
        skill TEXT,
        feature TEXT,
        story TEXT,
        requires_approval INTEGER NOT NULL DEFAULT 0,
        attempt INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 3,
        backoff_seconds REAL NOT NULL DEFAULT 30,
        not_before TEXT,
        reason TEXT,
        claimed_done_hint INTEGER NOT NULL DEFAULT 0,
        version INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (project_id, external_ref)
    );
    CREATE INDEX task_ready ON task(project_id, state, not_before);
    CREATE TABLE task_dependency (
        task_id TEXT NOT NULL REFERENCES task(id),
        depends_on_id TEXT NOT NULL REFERENCES task(id),
        PRIMARY KEY (task_id, depends_on_id)
    );
    CREATE INDEX task_dependency_reverse ON task_dependency(depends_on_id);
    CREATE TABLE execution (
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES task(id),
        attempt INTEGER NOT NULL,
        executor TEXT NOT NULL,
        status TEXT NOT NULL,
        lease_until TEXT NOT NULL,
        run_id TEXT,
        exit_code INTEGER,
        error TEXT,
        evidence_json TEXT,
        started_at TEXT NOT NULL,
        finished_at TEXT
    );
    CREATE INDEX execution_open ON execution(status, lease_until);
    CREATE TABLE validation (
        id INTEGER PRIMARY KEY,
        execution_id TEXT NOT NULL REFERENCES execution(id),
        name TEXT NOT NULL,
        passed INTEGER NOT NULL,
        details TEXT NOT NULL,
        recorded_at TEXT NOT NULL
    );
    CREATE TABLE approval (
        id INTEGER PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES task(id),
        execution_id TEXT REFERENCES execution(id),
        requested_at TEXT NOT NULL,
        decision TEXT,
        decided_by TEXT,
        comment TEXT,
        decided_at TEXT
    );
    CREATE TABLE audit_log (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        subject TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        prev_hash TEXT NOT NULL,
        hash TEXT NOT NULL
    );
    CREATE TABLE outbox (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        type TEXT NOT NULL,
        subject TEXT NOT NULL,
        project_id TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        published_at TEXT
    );
    """,
    # 3: agent and skill registry, execution monitoring (Phase 3)
    """
    CREATE TABLE skill (
        key TEXT PRIMARY KEY,
        version TEXT NOT NULL,
        description TEXT NOT NULL,
        requires_tools_json TEXT NOT NULL,
        validators_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE agent (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        integration TEXT,
        command TEXT,
        capacity INTEGER NOT NULL,
        environments_json TEXT NOT NULL,
        requires_tools_json TEXT NOT NULL,
        source TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        registered INTEGER NOT NULL DEFAULT 1,
        health TEXT NOT NULL DEFAULT 'unknown',
        health_reason TEXT,
        checked_at TEXT,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE agent_skill (
        agent_id TEXT NOT NULL REFERENCES agent(id),
        skill_key TEXT NOT NULL,
        version_constraint TEXT,
        PRIMARY KEY (agent_id, skill_key)
    );
    ALTER TABLE execution ADD COLUMN skill_version TEXT;
    ALTER TABLE execution ADD COLUMN log_path TEXT;
    CREATE INDEX execution_executor ON execution(executor, started_at);
    """,
    # 4: quality checks, test runs, test cases and defects (Phase 5)
    """
    CREATE TABLE quality_check (
        key TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        stage TEXT NOT NULL,
        required INTEGER NOT NULL,
        config_json TEXT NOT NULL,
        registered INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE test_run (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES project(id),
        check_key TEXT NOT NULL,
        kind TEXT NOT NULL,
        stage TEXT NOT NULL,
        trigger TEXT NOT NULL,
        execution_id TEXT REFERENCES execution(id),
        actor TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT NOT NULL,
        exit_code INTEGER,
        status TEXT NOT NULL,
        problem TEXT,
        generated INTEGER,
        executed INTEGER,
        passed INTEGER,
        failed INTEGER,
        skipped INTEGER,
        errors INTEGER,
        coverage REAL,
        findings_json TEXT NOT NULL,
        report_sha256 TEXT,
        log_path TEXT
    );
    CREATE INDEX test_run_check ON test_run(project_id, check_key, started_at);
    CREATE INDEX test_run_execution ON test_run(execution_id);
    CREATE TABLE test_case (
        run_id TEXT NOT NULL REFERENCES test_run(id),
        check_key TEXT NOT NULL,
        case_key TEXT NOT NULL,
        outcome TEXT NOT NULL,
        duration REAL,
        message TEXT,
        PRIMARY KEY (run_id, case_key)
    );
    CREATE INDEX test_case_key ON test_case(check_key, case_key);
    CREATE TABLE defect (
        id INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES project(id),
        check_key TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        source TEXT NOT NULL,
        title TEXT NOT NULL,
        detail TEXT,
        location TEXT,
        severity TEXT NOT NULL,
        priority TEXT,
        regression INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL,
        first_run_id TEXT NOT NULL,
        last_run_id TEXT NOT NULL,
        occurrences INTEGER NOT NULL,
        task_id TEXT REFERENCES task(id),
        waived_by TEXT,
        waiver_reason TEXT,
        opened_at TEXT NOT NULL,
        resolved_at TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        UNIQUE (project_id, fingerprint)
    );
    CREATE INDEX defect_status ON defect(project_id, status, severity);
    """,
    # 5: environments, builds, deployments, health, applied migrations (Phase 6)
    """
    CREATE TABLE environment (
        project_id TEXT NOT NULL REFERENCES project(id),
        name TEXT NOT NULL,
        config_json TEXT NOT NULL,
        config_hash TEXT NOT NULL,
        config_version INTEGER NOT NULL,
        registered INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, name)
    );
    CREATE TABLE build (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES project(id),
        version TEXT NOT NULL,
        commit_sha TEXT,
        dirty INTEGER,
        status TEXT NOT NULL,
        problem TEXT,
        artifact_path TEXT,
        artifact_sha256 TEXT,
        quality_json TEXT NOT NULL,
        log_path TEXT,
        actor TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT NOT NULL
    );
    CREATE INDEX build_version ON build(project_id, version, started_at);
    CREATE TABLE deployment (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES project(id),
        environment TEXT NOT NULL,
        kind TEXT NOT NULL,
        build_id TEXT NOT NULL REFERENCES build(id),
        version TEXT NOT NULL,
        status TEXT NOT NULL,
        reason TEXT,
        requested_by TEXT NOT NULL,
        requested_at TEXT NOT NULL,
        decided_by TEXT,
        decided_at TEXT,
        decision_comment TEXT,
        config_version INTEGER NOT NULL,
        infra_hash TEXT,
        plan_json TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        problem TEXT,
        rolled_back_to TEXT,
        log_path TEXT,
        version_no INTEGER NOT NULL DEFAULT 1
    );
    CREATE INDEX deployment_env ON deployment(project_id, environment, requested_at);
    CREATE TABLE environment_health (
        id INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES project(id),
        environment TEXT NOT NULL,
        checked_at TEXT NOT NULL,
        healthy INTEGER NOT NULL,
        detail TEXT,
        deployment_id TEXT
    );
    CREATE INDEX environment_health_env ON environment_health(project_id, environment, checked_at);
    CREATE TABLE migration_applied (
        project_id TEXT NOT NULL REFERENCES project(id),
        environment TEXT NOT NULL,
        name TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        deployment_id TEXT NOT NULL,
        applied_at TEXT NOT NULL,
        PRIMARY KEY (project_id, environment, name)
    );
    """,
    # 6: requirements intake, document checkpoints, change impact, reviewer instructions
    """
    ALTER TABLE task ADD COLUMN instructions TEXT;
    CREATE TABLE intake (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES project(id),
        requirements TEXT NOT NULL,
        requirements_sha256 TEXT NOT NULL,
        feature TEXT,
        run_id TEXT,
        status TEXT NOT NULL,            -- running | planned | failed
        problem TEXT,
        actor TEXT NOT NULL,
        created_at TEXT NOT NULL,
        finished_at TEXT
    );
    CREATE TABLE checkpoint (
        task_id TEXT PRIMARY KEY REFERENCES task(id),
        project_id TEXT NOT NULL REFERENCES project(id),
        intake_id TEXT REFERENCES intake(id),
        feature TEXT NOT NULL,
        kind TEXT NOT NULL,              -- requirements | specification | ux | architecture | planning
        documents_json TEXT NOT NULL,    -- feature-relative paths it covers
        baseline_json TEXT,              -- {path: sha256} when last validated
        supersedes TEXT REFERENCES task(id),
        created_at TEXT NOT NULL
    );
    CREATE INDEX checkpoint_feature ON checkpoint(project_id, feature, kind);
    CREATE TABLE impact (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES project(id),
        feature TEXT NOT NULL,
        checkpoint_task_id TEXT NOT NULL REFERENCES task(id),
        reapproval_task_id TEXT REFERENCES task(id),
        changed_json TEXT NOT NULL,
        affected_json TEXT NOT NULL,
        actor TEXT NOT NULL,
        detected_at TEXT NOT NULL
    );
    CREATE INDEX impact_feature ON impact(project_id, feature, detected_at);
    CREATE TABLE webhook_cursor (
        project_id TEXT NOT NULL REFERENCES project(id),
        name TEXT NOT NULL,
        last_seq INTEGER NOT NULL,
        failures INTEGER NOT NULL DEFAULT 0,
        next_attempt_at TEXT,
        last_error TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, name)
    );
    -- performance: per-subject history, readiness and audit lookups at 10k+ tasks
    CREATE INDEX outbox_subject ON outbox(project_id, subject, seq);
    CREATE INDEX outbox_project ON outbox(project_id, seq);
    CREATE INDEX execution_task ON execution(task_id, attempt);
    CREATE INDEX validation_execution ON validation(execution_id);
    CREATE INDEX approval_task ON approval(task_id, id);
    """,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ArtifactChanges:
    added: list[ArtifactRef] = field(default_factory=list)
    changed: list[ArtifactRef] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: int = 0

    @property
    def any(self) -> bool:
        return bool(self.added or self.changed or self.removed)


_OLD_GITIGNORE = "# Created by sdlc-orchestrator: local runtime state\n*\n"
GITIGNORE = ("# Created by sdlc-orchestrator. State, logs, inbox, token hashes and secrets are local;\n"
             "# the *.toml configuration (registry, quality, environments, notifications) is shared.\n"
             "*\n!.gitignore\n!*.toml\n")


def ensure_runtime_dir(directory: Path) -> Path:
    """Create the orchestrator's directory, with a .gitignore that keeps only configuration."""
    directory.mkdir(parents=True, exist_ok=True)
    ignore = directory / ".gitignore"
    if not ignore.exists() or ignore.read_text(encoding="utf-8") == _OLD_GITIGNORE:
        ignore.write_text(GITIGNORE, encoding="utf-8")
    return directory


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(str(path), isolation_level=None, timeout=30)
        self.db.execute("PRAGMA busy_timeout = 30000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    @classmethod
    def for_project(cls, project_root: Path) -> "Store":
        path = Path(project_root) / DEFAULT_DB
        ensure_runtime_dir(path.parent)
        return cls(path)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _migrate(self) -> None:
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(_MIGRATIONS):
            raise RuntimeError(f"{self.path} has schema {version}, newer than this orchestrator.")
        for number, script in enumerate(_MIGRATIONS[version:], start=version + 1):
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for statement in filter(str.strip, script.split(";")):
                    self.db.execute(statement)
                self.db.execute(f"PRAGMA user_version = {number}")
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    # -- artifacts -------------------------------------------------------

    def record_scan(self, feature: str, refs: Sequence[ArtifactRef]) -> ArtifactChanges:
        """Record one feature scan; return what changed since the last scan."""
        now = _now()
        changes = ArtifactChanges()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            current = {
                row[0]: row[1] for row in self.db.execute(
                    """SELECT path, sha256 FROM artifact_version AS v
                       WHERE feature = ? AND removed_at IS NULL
                         AND id = (SELECT MAX(id) FROM artifact_version WHERE path = v.path)""",
                    (feature,))
            }
            seen = set()
            for ref in refs:
                seen.add(ref.path)
                previous = current.get(ref.path)
                if previous == ref.sha256:
                    changes.unchanged += 1
                    continue
                self.db.execute(
                    "INSERT INTO artifact_version(path, feature, kind, sha256, size, seen_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (ref.path, ref.feature, ref.kind, ref.sha256, ref.size, now))
                (changes.changed if previous else changes.added).append(ref)
            for path in sorted(set(current) - seen):
                self.db.execute(
                    "UPDATE artifact_version SET removed_at = ?"
                    " WHERE id = (SELECT MAX(id) FROM artifact_version WHERE path = ?)",
                    (now, path))
                changes.removed.append(path)
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        return changes

    def artifact_history(self, path: str) -> list[tuple[str, str, str | None]]:
        """(sha256, seen_at, removed_at) for each version of a path, oldest first."""
        return list(self.db.execute(
            "SELECT sha256, seen_at, removed_at FROM artifact_version WHERE path = ? ORDER BY id",
            (path,)))

    # -- execution reports ----------------------------------------------

    def ingest_reports(self, reports: Iterable[ExecutionReport]) -> int:
        """Store reports, ignoring duplicates. Returns how many were new."""
        now = _now()
        new = 0
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for r in reports:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO execution_report VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (r.run_id, r.step_id, r.event, r.task_id, r.at, int(r.resumed),
                     json.dumps(r.evidence, sort_keys=True), now))
                new += cur.rowcount
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        return new

    def reports_for_task(self, task_id: str) -> list[tuple[str, str, str]]:
        """(run_id, event, evidence_json) for a task, in report order."""
        return list(self.db.execute(
            "SELECT run_id, event, evidence_json FROM execution_report"
            " WHERE task_id = ? ORDER BY rowid", (task_id,)))
