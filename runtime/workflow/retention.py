"""Conservative L2 retention: explicit ownership, completed runs and reference checks."""
from datetime import datetime, timezone, timedelta
import hashlib
from pathlib import Path
import sqlite3
import uuid

from runtime.tools.operations import workspace_path
from .store import RunStore, ExecutionError, writer_lock


def resources(root):
    store = RunStore(workspace_path(root, ".ai-product/executor/runs.sqlite"))
    with store.connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS l2_files(path TEXT PRIMARY KEY,run_id TEXT NOT NULL,
                    sha256 TEXT NOT NULL,status TEXT NOT NULL,archive_path TEXT)""")
    return store


def register_result(root, run_id, path):
    path = Path(path).resolve(strict=True)
    root = Path(root).resolve(strict=True)
    relative = path.relative_to(root).as_posix()
    if path.parent not in {workspace_path(root, ".ai-product/executor/tool-results"), workspace_path(root, ".ai-product/executor/tool-errors")}:
        raise ExecutionError("RETENTION_PATH_DENIED", "Only temporary tool output is managed")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with resources(root).connect() as db:
        db.execute("INSERT INTO l2_files VALUES(?,?,?,'LIVE',NULL)", (relative, run_id, digest))


def managed_path(root, relative, archived=False):
    path = workspace_path(root, relative)
    directories = {"l2-archive"} if archived else {"tool-results", "tool-errors"}
    if path.parent not in {workspace_path(root, ".ai-product/executor/" + name) for name in directories}:
        raise ExecutionError("RETENTION_PATH_DENIED", "Entry is outside managed temporary directories")
    return path


def reference_text(root, store):
    """Fail closed if text metadata cannot be inspected; binary payloads stay outside scan."""
    chunks = []
    total = 0
    for path in Path(root).rglob("*"):
        parts = path.relative_to(root).parts
        if any(p in {".git", "node_modules", "__pycache__"} for p in parts):
            continue
        if path.suffix.lower() not in {".json", ".jsonl", ".yaml", ".yml", ".md", ".txt"} or not path.is_file():
            continue
        if not path.resolve().is_relative_to(Path(root).resolve()):
            raise ExecutionError("RETENTION_SCAN_BLOCKED", "External text link cannot be inspected safely")
        data = path.read_bytes()
        total += len(data)
        if len(data) > 2097152 or total > 33554432:
            raise ExecutionError("RETENTION_SCAN_BLOCKED", "Reference scan exceeds budget")
        chunks.append(data.decode("utf-8"))
    # Include data held only in SQLite, especially reviews/receipts and memories.
    for db_path in {store.path, store.path.with_name("memory.sqlite")}:
        db_path = workspace_path(root, db_path.relative_to(Path(root).resolve()).as_posix())
        if not db_path.is_file():
            continue
        db = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
        try:
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for name in names:
                if name.startswith("sqlite_") or name.startswith("memory_fts") or name == "l2_files":
                    continue
                quoted = '"' + name.replace('"', '""') + '"'
                for row in db.execute("SELECT * FROM " + quoted):
                    for value in row:
                        if isinstance(value, str):
                            total += len(value.encode())
                            if total > 33554432:
                                raise ExecutionError("RETENTION_SCAN_BLOCKED", "Reference scan exceeds budget")
                            chunks.append(value)
        finally:
            db.close()
    return "\n".join(chunks)


def archive(root, retention_days=7, apply=False, now=None):
    from .project import ProjectAdapter
    if type(retention_days) is not int or retention_days < 1:
        raise ValueError("retention_days must be positive")
    project = ProjectAdapter(root)
    store = resources(project.root)
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=retention_days)
    with writer_lock(project.directory / "run.lock"), writer_lock(project.directory / "writer.lock"):
        project.cli("validate")
        with store.connect() as db:
            if db.execute("SELECT 1 FROM operations WHERE status='PENDING' LIMIT 1").fetchone():
                raise ExecutionError("RETENTION_PENDING_OPERATION", "Reconcile pending operations before archive")
            entries = db.execute("SELECT path,run_id,sha256,status,archive_path FROM l2_files WHERE status='LIVE'").fetchall()
            pending = [{"path": row[0], "archive_path": row[1]} for row in
                       db.execute("SELECT path,archive_path FROM l2_files WHERE status='ARCHIVING'")]
        if apply and pending:
            raise ExecutionError("RETENTION_RECOVERY_REQUIRED", "Use l2-archive dry run to list pending moves, then l2-restore each original path")
        import yaml
        plan = yaml.safe_load((project.root / ".ai-product/plan.yaml").read_text(encoding="utf-8"))
        completed_tasks = {task["id"] for task in plan["plan"]["tasks"] if task["status"] == "COMPLETED"}
        text = reference_text(project.root, store)
        report = {"apply": apply, "retention_days": retention_days, "eligible": [], "retained": [], "archived": [], "pending_recovery": pending}
        for relative, run_id, digest, _, _ in entries:
            path = managed_path(project.root, relative)
            try:
                state, _ = store.load(run_id)
            except ExecutionError:
                report["retained"].append({"path": relative, "reason": "UNKNOWN_OWNER"})
                continue
            if state["phase"] != "COMPLETED":
                report["retained"].append({"path": relative, "reason": "RUN_NOT_COMPLETED"})
                continue
            if state["task_id"] not in completed_tasks:
                report["retained"].append({"path": relative, "reason": "TASK_NOT_COMPLETED"})
                continue
            with store.connect() as db:
                completed = db.execute("SELECT observed_at FROM events WHERE run_id=? AND event LIKE '% -> COMPLETED' ORDER BY sequence DESC LIMIT 1", (run_id,)).fetchone()
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                report["retained"].append({"path": relative, "reason": "MISSING_OR_CHANGED"})
                continue
            if not completed or datetime.fromisoformat(completed[0]) > cutoff or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) > cutoff:
                report["retained"].append({"path": relative, "reason": "WITHIN_RETENTION"})
                continue
            if path.name in text or digest in text:
                report["retained"].append({"path": relative, "reason": "REFERENCED"})
                continue
            report["eligible"].append(relative)
        if apply:
            # Each move has a durable intent; recovery never overwrites current content.
            for relative in report["eligible"]:
                source = managed_path(project.root, relative)
                target = workspace_path(project.root, ".ai-product/executor/l2-archive/" + uuid.uuid4().hex + ".json")
                with store.connect() as db:
                    digest = db.execute("SELECT sha256 FROM l2_files WHERE path=?", (relative,)).fetchone()[0]
                if hashlib.sha256(source.read_bytes()).hexdigest() != digest or target.exists():
                    raise ExecutionError("RETENTION_CONFLICT", "Temporary file changed before archive")
                target.parent.mkdir(parents=True, exist_ok=True)
                with store.connect() as db:
                    db.execute("UPDATE l2_files SET status='ARCHIVING',archive_path=? WHERE path=?",
                               (target.relative_to(project.root).as_posix(), relative))
                source.replace(target)
                with store.connect() as db:
                    db.execute("UPDATE l2_files SET status='ARCHIVED' WHERE path=?", (relative,))
                report["archived"].append({"path": relative, "archive_path": target.relative_to(project.root).as_posix()})
        return report


def restore(root, relative):
    from .project import ProjectAdapter
    project = ProjectAdapter(root)
    store = resources(project.root)
    with writer_lock(project.directory / "run.lock"), writer_lock(project.directory / "writer.lock"):
        with store.connect() as db:
            row = db.execute("SELECT sha256,status,archive_path FROM l2_files WHERE path=?", (relative,)).fetchone()
        if not row or row[1] not in {"ARCHIVED", "ARCHIVING"}:
            raise ExecutionError("ARCHIVE_MISSING", "No recoverable archive entry")
        destination = managed_path(project.root, relative)
        archived = managed_path(project.root, row[2], archived=True)
        if destination.exists():
            if archived.exists() or not destination.is_file() or hashlib.sha256(destination.read_bytes()).hexdigest() != row[0]:
                raise ExecutionError("RESTORE_CONFLICT", "Current file will not be overwritten")
            # Move did not start, or restore finished before its journal update.
        else:
            if not archived.is_file() or hashlib.sha256(archived.read_bytes()).hexdigest() != row[0]:
                raise ExecutionError("ARCHIVE_CHANGED", "Archive hash mismatch")
            destination.parent.mkdir(parents=True, exist_ok=True)
            archived.replace(destination)
        with store.connect() as db:
            db.execute("UPDATE l2_files SET status='LIVE',archive_path=NULL WHERE path=?", (relative,))
        return {"restored": relative}
