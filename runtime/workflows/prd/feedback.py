"""Version-bound review feedback, kept separate from human approval receipts."""
import hashlib
import json
from jsonschema import Draft202012Validator
from runtime.workflow.store import ExecutionError
from runtime.tools.operations import workspace_path

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["reviewer", "origin", "baseline_sha256", "findings"],
    "properties": {
        "reviewer": {"type": "string", "minLength": 1},
        "origin": {"enum": ["AGENT", "HUMAN"]},
        "baseline_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "findings": {"type": "array", "minItems": 1, "maxItems": 20, "items": {
            "type": "object", "additionalProperties": False, "required": ["code", "location", "explanation", "required_change"],
            "properties": {name: {"type": "string", "minLength": 1}
                           for name in ["code", "location", "explanation", "required_change"]}}}
    }
}


def checked_feedback(root, baseline, feedback):
    if list(Draft202012Validator(SCHEMA).iter_errors(feedback)) or not baseline:
        raise ExecutionError("REVIEW_FEEDBACK_INVALID", "Version-bound review and baseline required")
    path = workspace_path(root, baseline)
    raw = path.read_bytes()
    if len(raw) > 65536:
        raise ExecutionError("REVIEW_FEEDBACK_INVALID", "Baseline exceeds 64 KiB")
    if hashlib.sha256(raw).hexdigest() != feedback["baseline_sha256"]:
        raise ExecutionError("REVIEW_FEEDBACK_STALE", "Review does not match the baseline")
    return {"feedback": feedback, "draft": json.loads(raw), "approval": "NOT_GRANTED_BY_FEEDBACK"}
