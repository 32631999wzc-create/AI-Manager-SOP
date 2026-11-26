"""SQLite state and operation journal, committed together with optimistic revisions."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

from runtime.contracts import validate_payload


class ExecutionError(ValueError):
    def __init__(self, code, message, category=None):
        super().__init__(message)
        self.code = code
        self.category = category


@contextmanager
def writer_lock(path):
    """OS lock releases on process death; file presence alone never implies ownership."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("a+b")
    if path.stat().st_size == 0:
        stream.write(b"0")
        stream.flush()
    stream.seek(0)
    locked = False
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            raise ExecutionError("WRITER_BUSY", "Another writer holds this project") from exc
        yield
    finally:
        if locked:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_UN)
        stream.close()


TRANSITIONS = {
    "INPUT_VALIDATION": {"CONTEXT_RETRIEVAL", "BLOCKED_INPUT"},
    "CONTEXT_RETRIEVAL": {"TASK_EXECUTION"},
    "TASK_EXECUTION": {"OUTPUT_VALIDATION"},
    "OUTPUT_VALIDATION": {"WAITING_REVIEW"},
    "WAITING_REVIEW": {"MEMORY_UPDATE", "CONTEXT_RETRIEVAL"},
    "MEMORY_UPDATE": {"COMPLETED"},
    "BLOCKED_INPUT": {"INPUT_VALIDATION"},
    "BUDGET_BLOCKED": {"CONTEXT_RETRIEVAL"},
    "INFRA_BLOCKED": {"CONTEXT_RETRIEVAL"},
    "CONTRACT_FAIL": {"CONTEXT_RETRIEVAL"},
    "COMPLETED": set(),
}
FAILURES = {"INFRA_BLOCKED", "CONTRACT_FAIL", "BUDGET_BLOCKED"}


class RunStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, state TEXT NOT NULL, input TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL, revision INTEGER NOT NULL, event TEXT NOT NULL, observed_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, request TEXT NOT NULL,
                    status TEXT NOT NULL, result TEXT);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=1)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def create(self, state, task_input):
        if not validate_payload("WorkflowState@1.0", state)["valid"]:
            raise ExecutionError("STATE_INVALID", "Invalid initial state")
        if not validate_payload("TaskInput@1.0", task_input)["valid"]:
            raise ExecutionError("INPUT_INVALID", "Invalid task input")
        if state["task_id"] != task_input["task_id"] or state["phase"] != "INPUT_VALIDATION" or state["revision"] != 0:
            raise ExecutionError("STATE_INVALID", "Initial state must match input at revision zero")
        with self.connect() as db:
            try:
                db.execute("INSERT INTO runs VALUES (?,?,?)", (state["run_id"], json.dumps(state), json.dumps(task_input)))
                self._event(db, state, "created")
            except sqlite3.IntegrityError as exc:
                raise ExecutionError("RUN_EXISTS", "Run already exists") from exc
        return deepcopy(state)

    def load(self, run_id):
        with self.connect() as db:
            row = db.execute("SELECT state,input FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise ExecutionError("RUN_MISSING", "Run does not exist")
        return json.loads(row[0]), json.loads(row[1])

    @staticmethod
    def _event(db, state, event):
        db.execute("INSERT INTO events(run_id,revision,event,observed_at) VALUES(?,?,?,?)",
                   (state["run_id"], state["revision"], event, datetime.now(timezone.utc).isoformat()))

    def save(self, run_id, expected_revision, phase, budget_usage=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise ExecutionError("RUN_MISSING", "Run does not exist")
            state = json.loads(row[0])
            if state["revision"] != expected_revision:
                raise ExecutionError("REVISION_CONFLICT", "Reload latest state")
            current = state["phase"]
            if phase != current and phase not in TRANSITIONS[current] and not (current != "COMPLETED" and phase in FAILURES):
                raise ExecutionError("TRANSITION_INVALID", current + " -> " + phase)
            if current in FAILURES | {"BLOCKED_INPUT"} and phase != current:
                state["attempt"] += 1
            state.update(phase=phase, revision=expected_revision + 1)
            if budget_usage is not None:
                state["budget_usage"] = deepcopy(budget_usage)
            if not validate_payload("WorkflowState@1.0", state)["valid"]:
                raise ExecutionError("STATE_INVALID", "Invalid state update")
            db.execute("UPDATE runs SET state=? WHERE id=?", (json.dumps(state), run_id))
            self._event(db, state, current + " -> " + phase)
        return state

    def operation(self, operation_id, request):
        """Persist intent before a legacy command; exact repeats share one result."""
        encoded = json.dumps(request, sort_keys=True)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT request,status,result FROM operations WHERE id=?", (operation_id,)).fetchone()
            if row:
                if row[0] != encoded:
                    raise ExecutionError("OPERATION_CONFLICT", "Operation ID already has another request")
                return row[1], json.loads(row[2]) if row[2] else None
            db.execute("INSERT INTO operations VALUES(?,?,?,NULL)", (operation_id, encoded, "PENDING"))
        return "NEW", None

    def finish_operation(self, operation_id, result):
        with self.connect() as db:
            cursor = db.execute("UPDATE operations SET status='DONE',result=? WHERE id=? AND status='PENDING'",
                                (json.dumps(result), operation_id))
            if cursor.rowcount != 1:
                raise ExecutionError("OPERATION_CONFLICT", "No pending operation")
