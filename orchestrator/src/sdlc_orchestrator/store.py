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


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(str(path), isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    @classmethod
    def for_project(cls, project_root: Path) -> "Store":
        return cls(Path(project_root) / DEFAULT_DB)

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
