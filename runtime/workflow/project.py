"""Compatibility adapter. Legacy commands retain ownership of canonical state."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import uuid

from runtime.contracts import validate_payload
from runtime.tools.operations import workspace_path
from .store import ExecutionError, RunStore, writer_lock

SCRIPTS = Path(__file__).resolve().parents[2] / "skills/ai-product-development/scripts"


def rules_hash():
    root = Path(__file__).resolve().parents[2]
    files = list((root / "runtime/contracts").glob("*.py")) + list((root / "runtime/contracts").glob("*.json"))
    files += list((SCRIPTS / "runtime_validation").glob("*.py"))
    files += list((root / "runtime/workflows/prd").glob("*.py")) + list((root / "runtime/workflows/prd").glob("*.json"))
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


class ProjectAdapter:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        if not (self.root / ".ai-product/manifest.yaml").is_file():
            raise ExecutionError("PROJECT_NOT_INITIALIZED", "Initialize with the existing project Runtime first")
        directory = workspace_path(self.root, ".ai-product/executor")
        self.store = RunStore(directory / "runs.sqlite")
        self.directory = directory
        with self.store.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, document TEXT NOT NULL)")

    def cli(self, command, *args):
        if command not in {"next", "resume", "validate", "status", "submit-result", "review-impact", "commit-artifact"}:
            raise ExecutionError("COMMAND_DENIED", "Command is outside adapter scope")
        try:
            process = subprocess.run([sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "project_runtime.py"),
                                      "--root", str(self.root), command, *map(str, args)],
                                     capture_output=True, text=True, encoding="utf-8", timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ExecutionError("INFRA_BLOCKED", "Legacy command could not complete") from exc
        try:
            document = json.loads(process.stdout)
        except ValueError as exc:
            raise ExecutionError("INFRA_BLOCKED", "Legacy command returned invalid JSON") from exc
        if process.returncode or not document.get("ok"):
            error = document.get("error", {})
            raise ExecutionError(error.get("code", "INFRA_BLOCKED"), error.get("message", "Legacy command failed"))
        return document["result"]

    def next(self):
        with writer_lock(self.directory / "writer.lock"):
            return self.cli("next")

    def receipt(self, relative, schema_id, rendered=None):
        path = workspace_path(self.root, relative)
        raw = path.read_bytes()
        payload = json.loads(raw)
        if schema_id == "PRD@1.0":
            from runtime.workflows.prd import check_prd, render_prd
            report = check_prd(payload)
            if not report["valid"]:
                raise ExecutionError("CONTRACT_FAIL", json.dumps(report))
            for source in payload["sources"]:
                source_path = workspace_path(self.root, source["path"])
                if not source_path.is_file() or hashlib.sha256(source_path.read_bytes()).hexdigest() != source["sha256"]:
                    raise ExecutionError("SOURCE_CHANGED", "PRD source no longer matches recorded hash")
            if rendered is None or workspace_path(self.root, rendered).read_text(encoding="utf-8") != render_prd(payload):
                raise ExecutionError("RENDER_MISMATCH", "Rendered document must match verified structured output")
        else:
            report = validate_payload(schema_id, payload)
        if not report["valid"]:
            raise ExecutionError("CONTRACT_FAIL", json.dumps(report))
        files = [relative] + ([rendered] if rendered else [])
        record = {"schema_id": schema_id, "rules_hash": rules_hash(), "report": report,
                  "source_files": payload["sources"] if schema_id == "PRD@1.0" else [],
                  "files": [{"path": value, "sha256": hashlib.sha256(workspace_path(self.root, value).read_bytes()).hexdigest()} for value in files],
                  "created_at": datetime.now(timezone.utc).isoformat()}
        receipt_id = uuid.uuid4().hex
        with self.store.connect() as db:
            db.execute("INSERT INTO receipts VALUES(?,?)", (receipt_id, json.dumps(record)))
        return receipt_id

    def verify_receipt(self, receipt_id):
        with self.store.connect() as db:
            row = db.execute("SELECT document FROM receipts WHERE id=?", (receipt_id,)).fetchone()
        if row is None:
            raise ExecutionError("RECEIPT_MISSING", "Validation receipt not found")
        record = json.loads(row[0])
        if record["rules_hash"] != rules_hash():
            raise ExecutionError("RECEIPT_STALE", "Validation rules changed")
        for item in record["files"] + record.get("source_files", []):
            path = workspace_path(self.root, item["path"])
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                raise ExecutionError("RECEIPT_STALE", "Output changed after validation")
        return record

    def submit(self, operation_id, task_id, receipt_id):
        with writer_lock(self.directory / "writer.lock"):
            record = self.verify_receipt(receipt_id)
            request = {"task_id": task_id, "receipt_id": receipt_id}
            status, result = self.store.operation(operation_id, request)
            if status == "DONE":
                return result
            if status == "PENDING":
                raise ExecutionError("OPERATION_UNCERTAIN", "Inspect legacy resume and review state before reconciling")
            submission = self.directory / ("submission-" + hashlib.sha256(operation_id.encode()).hexdigest() + ".json")
            submission.write_text(json.dumps({"result": "Validated candidate; human review required",
                                             "output_files": [item["path"] for item in record["files"]]}), encoding="utf-8")
            result = self.cli("submit-result", "--id", task_id, "--input", submission, "--validation-pass")
            self.store.finish_operation(operation_id, result)
            return result

    def reconcile_submission(self, operation_id):
        """Close an uncertain submit only when canonical pending-review evidence agrees."""
        import yaml
        with writer_lock(self.directory / "writer.lock"):
            with self.store.connect() as db:
                row = db.execute("SELECT request,status,result FROM operations WHERE id=?", (operation_id,)).fetchone()
            if row is None:
                raise ExecutionError("OPERATION_MISSING", "No recorded submission intent")
            request = json.loads(row[0])
            if row[1] == "DONE":
                return json.loads(row[2])
            if set(request) != {"task_id", "receipt_id"}:
                raise ExecutionError("OPERATION_UNCERTAIN", "Only submission intents can be reconciled")
            receipt = self.verify_receipt(request["receipt_id"])
            self.cli("validate")
            plan = yaml.safe_load((self.root / ".ai-product/plan.yaml").read_text(encoding="utf-8"))
            task = next((t for t in plan["plan"]["tasks"] if t["id"] == request["task_id"]), None)
            review_path = self.root / ".ai-product/reviews" / ("task-" + hashlib.sha256(request["task_id"].encode()).hexdigest() + ".yaml")
            if task is None or task["status"] != "WAITING_USER" or not review_path.is_file():
                raise ExecutionError("OPERATION_UNCERTAIN", "No matching canonical pending review; no replay performed")
            review = yaml.safe_load(review_path.read_text(encoding="utf-8"))
            attempt = review["attempts"][-1]
            if (review["task_id"] != request["task_id"] or attempt["decision"] != "PENDING"
                    or attempt["submitted_files"] != receipt["files"]):
                raise ExecutionError("OPERATION_UNCERTAIN", "Review evidence differs from original submission")
            result = {"status": "waiting_for_review", "task_id": request["task_id"],
                      "review_record": review_path.relative_to(self.root).as_posix()}
            self.store.finish_operation(operation_id, result)
            return result
