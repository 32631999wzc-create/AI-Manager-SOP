"""Build a version-bound review packet without approving or advancing a task."""
import json

from runtime.evaluation import RUBRIC_CRITERIA
from runtime.workflow.project import ProjectAdapter
from runtime.workflow.store import ExecutionError, writer_lock


def review_packet(root, run_id):
    project = ProjectAdapter(root)
    with writer_lock(project.directory / "run.lock"), writer_lock(project.directory / "writer.lock"):
        state, task = project.store.load(run_id)
        if state["phase"] != "WAITING_REVIEW":
            raise ExecutionError("TRIAL_REVIEW_NOT_READY", "A submitted PRD awaiting review is required")
        with project.store.connect() as db:
            row = db.execute("SELECT request,status FROM operations WHERE id=?", ("prd-" + run_id,)).fetchone()
        if not row or row[1] != "DONE":
            raise ExecutionError("TRIAL_SUBMISSION_UNCONFIRMED", "Reconcile the submission before review")
        request = json.loads(row[0])
        if request.get("task_id") != state["task_id"]:
            raise ExecutionError("TRIAL_SUBMISSION_MISMATCH", "Submission belongs to a different task")
        receipt = project.verify_receipt(request["receipt_id"])
        if receipt["schema_id"] != "PRD@1.0":
            raise ExecutionError("TRIAL_SUBMISSION_MISMATCH", "PRD validation receipt required")
        digest = receipt["files"][0]["sha256"]
        return {"schema_version": "1.0", "run_id": run_id, "task_id": state["task_id"],
                "project_id": task["project_id"], "receipt_id": request["receipt_id"],
                "artifacts": receipt["files"], "source_refs": receipt["source_files"],
                "budget_usage": state["budget_usage"], "approval": "NOT_GRANTED",
                "professional_review_template": {"artifact_sha256": digest, "reviewer": "", "origin": "HUMAN",
                    "rubric_version": "candidate-v1", "scores": {key: None for key in RUBRIC_CRITERIA},
                    "rationales": {key: "" for key in RUBRIC_CRITERIA}, "vetoes": []},
                "revision_feedback_template": {"reviewer": "", "origin": "HUMAN", "baseline_sha256": digest, "findings": []},
                "observation_template": {"schema_version": "1.0", "case_id": run_id, "human_accepted": None,
                                         "cost_usd": None, "duration_ms": None},
                "instructions": ["Review current artifacts and sources; replace template placeholders with actual judgments",
                                 "Scores and feedback do not grant canonical task approval",
                                 "Record observed metrics only; keep unobserved values unknown"]}
