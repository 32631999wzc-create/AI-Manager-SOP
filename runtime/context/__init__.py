"""Deterministic context assembly, source hashing and conservative byte accounting."""
import hashlib
import json
from pathlib import Path

from runtime.tools.operations import read
from runtime.workflow.store import ExecutionError


def build_context(instructions, references, root, byte_budget, memories=()):
    packet = {"instructions": instructions, "materials": [], "memories": [], "omitted_refs": []}
    def size(value):
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    if size(packet) > byte_budget:
        raise ExecutionError("BUDGET_BLOCKED", "Required instructions exceed context budget")
    seen = set()
    for reference in references:
        source = read({"path": reference["path"]}, root)
        if source["sha256"] != reference["sha256"]:
            raise ExecutionError("SOURCE_CHANGED", "Source hash no longer matches")
        if source["sha256"] in seen:
            continue
        seen.add(source["sha256"])
        candidate = {"path": source["path"], "sha256": source["sha256"], "text": source["text"]}
        packet["materials"].append(candidate)
        if size(packet) > byte_budget:
            packet["materials"].pop()
            if reference.get("required", True):
                raise ExecutionError("BUDGET_BLOCKED", "Required source does not fit")
            packet["omitted_refs"].append(reference["path"])
    for memory in memories:
        packet["memories"].append(memory)
        if size(packet) > byte_budget:
            packet["memories"].pop()
            break
    encoded = json.dumps(packet, ensure_ascii=False)
    if len(encoded.encode()) > byte_budget:
        raise ExecutionError("BUDGET_BLOCKED", "Context metadata exceeds budget")
    return {"packet": packet, "input": encoded, "estimated_tokens": len(encoded.encode()),
            "token_measurement": "utf8_bytes_conservative_estimate", "sha256": hashlib.sha256(encoded.encode()).hexdigest()}
