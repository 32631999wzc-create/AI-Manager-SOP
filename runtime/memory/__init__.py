"""Scoped SQLite memory; candidate promotion requires an explicit human review."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import uuid

from runtime.telemetry import redact
from runtime.workflow.store import ExecutionError


class MemoryStore:
    def __init__(self, path, user_id, project_id):
        if not user_id or not project_id:
            raise ValueError("Explicit memory scope required")
        self.path, self.user, self.project = Path(path), user_id, project_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY, user_id TEXT, project_id TEXT,
                       layer TEXT, content TEXT, provenance TEXT, trust TEXT, created_at TEXT, expires_at TEXT,
                       owner TEXT, supersedes TEXT, content_hash TEXT, limits TEXT)""")
            try:
                db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(id UNINDEXED, content)")
                self.fts = True
            except sqlite3.OperationalError:
                self.fts = False
            db.execute("CREATE TABLE IF NOT EXISTS conversations(session TEXT, user_id TEXT, project_id TEXT, task_id TEXT, messages TEXT, PRIMARY KEY(session,user_id,project_id))")
            if "expires_at" not in {r[1] for r in db.execute("PRAGMA table_info(conversations)")}:
                db.execute("ALTER TABLE conversations ADD COLUMN expires_at TEXT")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete=ON")
            with db:
                yield db
        finally:
            db.close()

    def propose(self, content, provenance, layer="L3", limits="", ttl_days=None):
        if layer not in {"L1", "L2", "L3"} or not content.strip() or not provenance:
            raise ValueError("Content, provenance and valid layer required")
        text = redact(content)
        now = datetime.now(timezone.utc)
        days = ttl_days if ttl_days is not None else {"L1": 30, "L2": 7, "L3": 90}[layer]
        if type(days) is not int or days < 1:
            raise ValueError("Positive retention required")
        expires = (now + timedelta(days=days)).isoformat()
        digest = hashlib.sha256(text.encode()).hexdigest()
        with self.connect() as db:
            existing = db.execute("SELECT id FROM memories WHERE user_id=? AND project_id=? AND layer=? AND content_hash=? AND trust!='INVALIDATED' AND expires_at>?",
                                  (self.user, self.project, layer, digest, now.isoformat())).fetchone()
            if existing:
                return existing["id"]
            key = uuid.uuid4().hex
            db.execute("INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (key, self.user, self.project, layer, text, json.dumps(provenance), "CANDIDATE",
                        now.isoformat(), expires, None, None, digest, limits))
            if self.fts:
                db.execute("INSERT INTO memory_fts VALUES(?,?)", (key, text))
        return key

    def show(self, key):
        with self.connect() as db:
            row = db.execute("SELECT * FROM memories WHERE id=? AND user_id=? AND project_id=?",
                             (key, self.user, self.project)).fetchone()
        if row is None:
            raise ExecutionError("MEMORY_NOT_FOUND", "Memory unavailable in this scope")
        result = dict(row)
        result["provenance"] = json.loads(result["provenance"])
        return result

    def approve(self, key, reviewer, verified_result_ref):
        record = self.show(key)
        if not reviewer.strip() or not verified_result_ref or not record["limits"].strip():
            raise ExecutionError("MEMORY_REVIEW_REQUIRED", "Reviewer, verified result and applicability limits required")
        if record["trust"] != "CANDIDATE" or record["expires_at"] <= datetime.now(timezone.utc).isoformat():
            raise ExecutionError("MEMORY_REVIEW_REQUIRED", "Only current candidates may be promoted")
        with self.connect() as db:
            provenance = record["provenance"] + [verified_result_ref]
            db.execute("UPDATE memories SET trust='APPROVED',owner=?,provenance=? WHERE id=?",
                       (reviewer, json.dumps(provenance), key))

    def list(self):
        with self.connect() as db:
            rows = db.execute("SELECT id FROM memories WHERE user_id=? AND project_id=? ORDER BY created_at DESC",
                              (self.user, self.project)).fetchall()
        return [self.show(row["id"]) for row in rows]

    def search(self, query, top_k=8):
        if type(top_k) is not int or not 1 <= top_k <= 100:
            raise ValueError("top_k must be 1..100")
        terms = set(re.findall(r"\w+", query.lower()))
        if not terms:
            return []
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            if self.fts and not re.search(r"[\u3400-\u9fff]", query):
                expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in sorted(terms))
                rows = db.execute("""SELECT m.id FROM memories m JOIN memory_fts f ON m.id=f.id
                    WHERE memory_fts MATCH ? AND m.user_id=? AND m.project_id=?
                    AND m.trust='APPROVED' AND m.expires_at>? ORDER BY bm25(memory_fts) LIMIT ?""",
                    (expression, self.user, self.project, now, top_k * 4)).fetchall()
            else:
                predicates = " OR ".join("instr(lower(content), ?) > 0" for _ in terms)
                rows = db.execute("SELECT id FROM memories WHERE user_id=? AND project_id=? AND trust='APPROVED' AND expires_at>? AND ("
                                  + predicates + ") ORDER BY created_at DESC LIMIT ?",
                                  (self.user, self.project, now, *sorted(terms), top_k * 4)).fetchall()
        records = [self.show(row["id"]) for row in rows]
        ranked = [(sum(term in r["content"].lower() for term in terms), r) for r in records]
        ranked = sorted((item for item in ranked if item[0]), key=lambda x: (x[0], x[1]["created_at"]), reverse=True)
        return [r for _, r in ranked[:top_k]]

    def invalidate(self, key):
        self.show(key)
        with self.connect() as db:
            db.execute("UPDATE memories SET trust='INVALIDATED' WHERE id=?", (key,))

    def copy_preference(self, key, target, reviewer, approved_sha256):
        """Explicit snapshot transfer; destination review remains mandatory."""
        record = self.show(key)
        if self.user != target.user or self.project == target.project:
            raise ExecutionError("MEMORY_SCOPE_DENIED", "Transfer requires the same user and a different project")
        if (not isinstance(reviewer, str) or not reviewer.strip() or approved_sha256 != record["content_hash"]
                or record["layer"] != "L3" or record["trust"] != "APPROVED"
                or record["expires_at"] <= datetime.now(timezone.utc).isoformat()):
            raise ExecutionError("MEMORY_TRANSFER_DENIED", "Explicit current approved preference hash and reviewer required")
        remaining = (datetime.fromisoformat(record["expires_at"]) - datetime.now(timezone.utc)).total_seconds()
        if remaining < 86400:
            raise ExecutionError("MEMORY_TRANSFER_DENIED", "Source expires within one day")
        origin = {"kind": "explicit_preference_snapshot", "source_project": self.project, "source_id": key,
                  "source_sha256": approved_sha256, "authorized_by": reviewer,
                  "target_project": target.project, "source_expires_at": record["expires_at"]}
        with target.connect() as db:
            exists = db.execute("SELECT 1 FROM memories WHERE user_id=? AND project_id=? AND content_hash=? AND trust!='INVALIDATED' AND expires_at>?",
                                (target.user, target.project, record["content_hash"], datetime.now(timezone.utc).isoformat())).fetchone()
        if exists:
            raise ExecutionError("MEMORY_TRANSFER_CONFLICT", "Review the existing destination record before transfer")
        return target.propose(record["content"], [origin], limits=record["limits"], ttl_days=int(remaining // 86400))

    def edit(self, key, content, provenance, limits):
        old = self.show(key)
        if redact(content) == old["content"]:
            raise ValueError("Content unchanged; create an explicit review instead")
        new = self.propose(content, provenance, old["layer"], limits)
        with self.connect() as db:
            db.execute("UPDATE memories SET supersedes=? WHERE id=?", (key, new))
            db.execute("UPDATE memories SET trust='INVALIDATED' WHERE id=?", (key,))
        return new

    def delete(self, key):
        self.show(key)
        with self.connect() as db:
            if self.fts:
                db.execute("DELETE FROM memory_fts WHERE id=?", (key,))
            db.execute("DELETE FROM memories WHERE id=?", (key,))
        # No automatic backup copies are made. SQLite free pages are rewritten.
        with self.connect() as db:
            db.execute("VACUUM")
        return {"deleted": key, "managed_backups": [], "external_backups": "User-managed copies require separate deletion"}

    def cleanup(self):
        expired = [r["id"] for r in self.list() if r["expires_at"] <= datetime.now(timezone.utc).isoformat()]
        for key in expired:
            self.delete(key)
        with self.connect() as db:
            db.execute("DELETE FROM conversations WHERE user_id=? AND project_id=? AND (expires_at IS NULL OR expires_at<=?)",
                       (self.user, self.project, datetime.now(timezone.utc).isoformat()))
        return expired

    def save_conversation(self, session_id, task_id, messages):
        if not session_id or not task_id or not isinstance(messages, list):
            raise ValueError("Session, task and message list required")
        for message in messages:
            if (not isinstance(message, dict) or set(message) - {"role", "content", "pinned"}
                    or message.get("role") not in {"user", "assistant"} or not isinstance(message.get("content"), str)):
                raise ValueError("Invalid conversation message")
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO conversations(session,user_id,project_id,task_id,messages,expires_at) VALUES(?,?,?,?,?,?)",
                       (session_id, self.user, self.project, task_id, json.dumps(redact(messages)),
                        (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()))

    def conversation(self, session_id, byte_budget=16000):
        with self.connect() as db:
            row = db.execute("SELECT messages FROM conversations WHERE session=? AND user_id=? AND project_id=? AND expires_at>?",
                             (session_id, self.user, self.project, datetime.now(timezone.utc).isoformat())).fetchone()
        if row is None:
            raise ExecutionError("MEMORY_NOT_FOUND", "Conversation unavailable in scope")
        return conversation_context(json.loads(row["messages"]), byte_budget)

    def delete_conversation(self, session_id):
        with self.connect() as db:
            db.execute("DELETE FROM conversations WHERE session=? AND user_id=? AND project_id=?", (session_id, self.user, self.project))
        with self.connect() as db:
            db.execute("VACUUM")


def conversation_context(messages, byte_budget=16000):
    """Preserve explicit pinned constraints and latest messages; flag omitted history."""
    pinned = [m for m in messages if m.get("pinned")]
    recent = [m for m in messages if not m.get("pinned")]
    if len(json.dumps(pinned, ensure_ascii=False).encode()) > byte_budget:
        raise ExecutionError("BUDGET_BLOCKED", "Pinned instructions exceed context budget")
    selected = list(pinned)
    omitted = 0
    excerpts = []
    for message in reversed(recent):
        candidate = selected + [message]
        if len(json.dumps(candidate, ensure_ascii=False).encode()) <= byte_budget:
            selected.append(message)
        else:
            omitted += 1
            excerpts.append({"role": message.get("role"), "excerpt": message.get("content", "")[:80],
                             "sha256": hashlib.sha256(message.get("content", "").encode()).hexdigest()})
    return {"pinned": pinned, "recent": list(reversed(selected[len(pinned):])),
            "summary": {"omitted_messages": omitted, "mode": "extractive_preview", "excerpts": excerpts[:4],
                        "requires_retrieval": bool(omitted)}}
