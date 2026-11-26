"""Trace metadata only; raw inputs, outputs and credentials are never logged."""
from datetime import datetime, timezone
import json
import re

FIELDS = frozenset({"run_id", "task_id", "span_id", "parent_span_id", "workflow_version", "skill_hash",
                    "schema_version", "tool_version", "phase", "attempt", "status", "error_code", "input_hash",
                    "output_hash", "source_refs", "duration_ms", "token_usage", "estimated_cost", "usage_source"})


def redact(value):
    if isinstance(value, str):
        value = re.sub(r"(?i)(bearer\s+)[^\s\"']+", r"\1[REDACTED]", value)
        value = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[REDACTED]", value)
        return re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[EMAIL]", value)
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if re.search(r"(?i)key|secret|password|authorization", k) else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def trace(path, event):
    if set(event) - FIELDS:
        raise ValueError("Trace contains unregistered fields")
    safe = {**redact(event), "observed_at": datetime.now(timezone.utc).isoformat()}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(safe, ensure_ascii=False, allow_nan=False) + "\n")
