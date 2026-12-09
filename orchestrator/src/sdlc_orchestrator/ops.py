"""Operations: ``sdlc doctor`` (is this installation healthy?) and ``sdlc backup``.

Each doctor check reports ``ok``, ``warn`` or ``error`` with a reason and,
where there is one, the command that fixes it. Errors make ``doctor`` exit 3,
so it can gate a deployment pipeline or a cron job.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

from .engine import Orchestrator, _ts
from .store import _MIGRATIONS, GITIGNORE, Store

ORCH = Path(".specify") / "orchestrator"


def _check(name: str, status: str, detail: str, fix: str | None = None) -> dict[str, Any]:
    return {"check": name, "status": status, "detail": detail, **({"fix": fix} if fix else {})}


def _guard(name: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return fn()
    except Exception as exc:  # a check that cannot run is itself a finding
        return _check(name, "error", f"could not check: {type(exc).__name__}: {exc}")


def doctor(engine: Orchestrator, root: Path, project_id: str | None, *,
           specify_bin: str | None = None) -> dict[str, Any]:
    root = Path(root)
    checks: list[dict[str, Any]] = []
    add = checks.append
    if project_id is None:
        add(_check("project", "warn", "this project is not registered with the orchestrator",
                   "sdlc init --name NAME --actor YOU"))

    def database():
        version = engine.db.execute("PRAGMA user_version").fetchone()[0]
        quick = engine.db.execute("PRAGMA quick_check").fetchone()[0]
        if quick != "ok":
            return _check("database", "error", f"integrity check failed: {quick}", "restore from `sdlc backup`")
        if version != len(_MIGRATIONS):
            return _check("database", "error", f"schema v{version}, expected v{len(_MIGRATIONS)}")
        mode = engine.db.execute("PRAGMA journal_mode").fetchone()[0]
        return _check("database", "ok", f"schema v{version}, integrity ok, journal {mode}")
    add(_guard("database", database))

    def audit():
        broken = engine.verify_audit()
        n = engine._one("SELECT COUNT(*) AS n FROM audit_log")["n"]
        return (_check("audit chain", "error", f"hash chain broken at seq {broken}") if broken is not None
                else _check("audit chain", "ok", f"{n} entries verified"))
    add(_guard("audit chain", audit))

    def speckit():
        exe = shutil.which(specify_bin or os.environ.get("SDLC_SPECIFY_BIN") or "specify")
        if exe is None:
            return _check("spec kit", "error", "the specify CLI is not on PATH", "install Spec Kit")
        return _check("spec kit", "ok", exe)
    add(_guard("spec kit", speckit))

    def bridge():
        from .speckit.bridge import STEP_ID, WORKFLOW_IDS, _asset_dir, _declared_version
        stale, missing = [], []
        if not (root / ".specify" / "workflows" / "steps" / STEP_ID).is_dir():
            missing.append(STEP_ID)
        for wid in WORKFLOW_IDS:
            installed = root / ".specify" / "workflows" / wid / "workflow.yml"
            if not installed.is_file():
                missing.append(wid)
            elif _declared_version(installed) != _declared_version(_asset_dir(wid) / "workflow.yml"):
                stale.append(wid)
        if missing or stale:
            parts = ([f"missing: {', '.join(missing)}"] if missing else []) + \
                    ([f"outdated: {', '.join(stale)}"] if stale else [])
            return _check("spec kit bridge", "warn", "; ".join(parts), "sdlc install-bridge")
        return _check("spec kit bridge", "ok", f"{len(WORKFLOW_IDS)} workflows and the report step are current")
    add(_guard("spec kit bridge", bridge))

    def configs():
        from . import notify, registry
        from .delivery import config as dconfig
        from .quality import config as qconfig
        problems, found = [], []
        for label, path, loader in (("registry", registry.MANIFEST, registry.load),
                                    ("quality", qconfig.MANIFEST, qconfig.load),
                                    ("environments", dconfig.MANIFEST, dconfig.load),
                                    ("notifications", notify.MANIFEST, notify.load)):
            if not (root / path).is_file():
                continue
            found.append(label)
            try:
                loader(root)
            except Exception as exc:
                problems.append(f"{path.name}: {exc}")
        if problems:
            return _check("configuration", "error", "; ".join(problems))
        return _check("configuration", "ok", f"valid: {', '.join(found)}" if found else "no configuration files")
    add(_guard("configuration", configs))

    def secrets():
        folder = root / ORCH / "secrets"
        loose = [p.name for p in sorted(folder.glob("*")) if p.is_file()
                 and os.name != "nt" and p.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO)] if folder.is_dir() else []
        return (_check("secrets", "error", f"readable by others: {', '.join(loose)}", "chmod 600 those files")
                if loose else _check("secrets", "ok", "secret files are private"))
    add(_guard("secrets", secrets))

    def gitignore():
        path = root / ORCH / ".gitignore"
        if not path.is_file():
            return _check("git ignore", "warn", "missing", "run any sdlc command to recreate it")
        if path.read_text(encoding="utf-8") != GITIGNORE:
            return _check("git ignore", "warn", "customised; make sure state.db, secrets/ and api-tokens.json"
                          " stay ignored and *.toml configuration is committed")
        return _check("git ignore", "ok", "runtime state ignored, configuration tracked")
    add(_guard("git ignore", gitignore))

    def leases():
        now = _ts(engine.clock())
        stale = engine._one("SELECT COUNT(*) AS n FROM execution WHERE status = 'running' AND lease_until < ?",
                            (now,))["n"]
        return (_check("executions", "warn", f"{stale} execution(s) past their lease", "sdlc recover")
                if stale else _check("executions", "ok", "no expired leases"))
    add(_guard("executions", leases))

    def deployments():
        running = engine._all("SELECT id, environment, started_at FROM deployment WHERE project_id = ?"
                              " AND status = 'running'", (project_id,))
        return (_check("deployments", "warn", "running: " + ", ".join(f"{r['environment']} ({r['id']})"
                                                                     for r in running),
                       "if no `sdlc deploy execute` is running, `sdlc deploy recover`")
                if running else _check("deployments", "ok", "none in progress"))
    add(_guard("deployments", deployments))

    def intakes():
        hour_ago = _ts(engine.clock() - timedelta(hours=1))
        stuck = engine._all("SELECT id FROM intake WHERE project_id = ? AND status = 'running' AND created_at < ?",
                            (project_id, hour_ago))
        return (_check("intake", "warn", f"planning started over an hour ago and never finished: "
                       f"{', '.join(r['id'] for r in stuck)}",
                       "check `specify workflow list`, resume the run, then `sdlc start --feature`")
                if stuck else _check("intake", "ok", "no stuck planning runs"))
    add(_guard("intake", intakes))

    def webhooks():
        failing = engine._all("SELECT name, failures, last_error FROM webhook_cursor WHERE project_id = ?"
                              " AND failures > 0", (project_id,))
        return (_check("notifications", "warn", "; ".join(f"{r['name']}: {r['failures']} failure(s), {r['last_error']}"
                                                         for r in failing))
                if failing else _check("notifications", "ok", "no failing webhooks"))
    add(_guard("notifications", webhooks))

    def tokens():
        from .server import TOKENS, _load_tokens
        path = root / TOKENS
        if not path.is_file() or not _load_tokens(root):
            return _check("api tokens", "warn", "none: `sdlc serve` will refuse every request",
                          "sdlc token add --actor NAME --role ROLE")
        roles = {t.get("role") for t in _load_tokens(root)}
        if "admin" not in roles:
            return _check("api tokens", "warn", "no admin token: production releases cannot be made over HTTP")
        return _check("api tokens", "ok", f"roles present: {', '.join(sorted(r for r in roles if r))}")
    add(_guard("api tokens", tokens))

    worst = "error" if any(c["status"] == "error" for c in checks) else \
        "warn" if any(c["status"] == "warn" for c in checks) else "ok"
    return {"status": worst, "all_passed": worst != "error", "checks": checks}


def backup(store: Store, destination: Path) -> dict[str, Any]:
    """A consistent online copy of the state database (SQLite backup API), verified after writing."""
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(f"{destination} exists; choose a new file name")
    destination.parent.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(str(destination))
    try:
        store.db.backup(target)
        check = target.execute("PRAGMA integrity_check").fetchone()[0]
        version = target.execute("PRAGMA user_version").fetchone()[0]
    finally:
        target.close()
    if check != "ok":
        destination.unlink(missing_ok=True)
        raise RuntimeError(f"backup failed its integrity check: {check}")
    os.chmod(destination, 0o600)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    return {"path": str(destination), "bytes": destination.stat().st_size, "sha256": digest,
            "schema_version": version, "integrity": check}
