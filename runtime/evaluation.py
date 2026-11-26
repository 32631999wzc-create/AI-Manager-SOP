"""Explicit metrics with denominators and version-matched comparisons."""
import math
import json
from pathlib import Path
from statistics import mean
from jsonschema import Draft202012Validator

OBSERVATION = json.loads((Path(__file__).parent / "contracts/evaluation-observation.v1.json").read_text(encoding="utf-8"))


def validate_observations(runs):
    if not isinstance(runs, list):
        raise ValueError("runs must be a list")
    validator = Draft202012Validator(OBSERVATION)
    for index, record in enumerate(runs):
        errors = list(validator.iter_errors(record))
        if errors:
            raise ValueError("runs[" + str(index) + "]: " + errors[0].message)
        if any(type(v) is float and not math.isfinite(v) for v in record.values()):
            raise ValueError("Observations must be finite")
        if record.get("tool_success", 0) > record.get("tool_calls", 0):
            raise ValueError("Tool successes exceed calls")
        if record.get("recovery_success") is True and record.get("recovery_attempted") is not True:
            raise ValueError("Recovery success requires an attempt")

RUBRIC_CRITERIA = ("user_problem", "evidence_assumptions", "scope_consistency", "failure_recovery",
                   "observable_requirements", "executable_acceptance", "benefit_measurement", "pm_handoff")


def professional_assessment(document):
    """Validate a supplied review, not infer professional quality from field presence."""
    required = {"artifact_sha256", "reviewer", "origin", "rubric_version", "scores", "rationales", "vetoes"}
    if not isinstance(document, dict) or set(document) != required:
        raise ValueError("Professional review fields do not match contract")
    import re
    if not isinstance(document["artifact_sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", document["artifact_sha256"]):
        raise ValueError("Review must bind to an artifact hash")
    if document["origin"] not in {"AGENT", "HUMAN"} or not all(isinstance(document[k], str) and document[k].strip() for k in ("reviewer", "rubric_version")):
        raise ValueError("Explicit reviewer, origin and rubric version required")
    scores, rationales = document["scores"], document["rationales"]
    if not isinstance(scores, dict) or set(scores) != set(RUBRIC_CRITERIA) or not isinstance(rationales, dict) or set(rationales) != set(RUBRIC_CRITERIA):
        raise ValueError("All eight criteria require scores and rationales")
    if any(type(v) is not int or not 0 <= v <= 2 for v in scores.values()):
        raise ValueError("Scores must be integers in 0..2")
    if any(not isinstance(v, str) or not v.strip() for v in rationales.values()):
        raise ValueError("Each judgment requires an explanation referencing the reviewed material")
    if not isinstance(document["vetoes"], list) or any(not isinstance(v, str) or not v.strip() for v in document["vetoes"]):
        raise ValueError("Vetoes must be explicit nonempty findings")
    total = sum(scores.values())
    qualified = total >= 13 and all(scores[k] > 0 for k in ("evidence_assumptions", "scope_consistency", "executable_acceptance")) and not document["vetoes"]
    return {"artifact_sha256": document["artifact_sha256"], "total": total, "maximum": 16,
            "rubric_version": document["rubric_version"], "origin": document["origin"],
            "candidate_threshold_met": qualified, "adoption": "NOT_GRANTED",
            "verdict": "REVISION_REQUIRED" if not qualified else "HUMAN_REVIEW_REQUIRED",
            "threshold_status": "PROPOSED_PENDING_OWNER_ADOPTION"}


def percentile(values, fraction):
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)] if values else None


def metrics(runs):
    validate_observations(runs)
    valid = [r for r in runs if r.get("valid_task", True)]
    def rate(numerator, denominator):
        return {"numerator": numerator, "denominator": denominator,
                "rate": numerator / denominator if denominator else None}
    durations = [r["duration_ms"] for r in valid if isinstance(r.get("duration_ms"), (int, float))]
    costs = [r["cost_usd"] for r in valid if isinstance(r.get("cost_usd"), (int, float))]
    judged = [r for r in valid if type(r.get("human_accepted")) is bool]
    recoveries = [r for r in valid if r.get("recovery_attempted")]
    return {"tasks": len(valid),
            "completion": rate(sum(r.get("completed") is True for r in valid), len(valid)),
            "schema_first_pass": rate(sum(r.get("schema_first_pass") is True for r in valid), len(valid)),
            "human_adoption": rate(sum(r["human_accepted"] for r in judged), len(judged)),
            "tool_success": rate(sum(r.get("tool_success", 0) for r in valid), sum(r.get("tool_calls", 0) for r in valid)),
            "recovery_success": rate(sum(r.get("recovery_success") is True for r in recoveries), len(recoveries)),
            "latency_ms": {"p50": percentile(durations, .5), "p95": percentile(durations, .95), "observed": len(durations)},
            "cost_usd": {"mean": mean(costs) if costs else None, "observed": len(costs), "unknown": len(valid) - len(costs)},
            "tokens": sum(r.get("tokens", 0) for r in valid)}


def compare(baseline, candidate):
    if not isinstance(baseline, dict) or not isinstance(candidate, dict):
        raise ValueError("Comparison sides must be objects")
    required = {"dataset_hash", "model", "budget_hash", "case_ids"}
    if not required <= baseline.keys() or not required <= candidate.keys():
        raise ValueError("Comparison requires dataset, model, budget and case IDs")
    if any(baseline[k] != candidate[k] for k in required):
        raise ValueError("Comparison inputs differ")
    if not isinstance(baseline["case_ids"], list) or any(not isinstance(k, str) or not k.strip() for k in baseline["case_ids"]):
        raise ValueError("case_ids must be a list of nonempty strings")
    if len(set(baseline["case_ids"])) != len(baseline["case_ids"]):
        raise ValueError("Duplicate case IDs")
    for side in (baseline, candidate):
        validate_observations(side["runs"])
        ids = [run.get("case_id") for run in side["runs"]]
        if len(ids) != len(set(ids)) or set(ids) != set(side["case_ids"]):
            raise ValueError("Each declared case requires exactly one observation on each side")
    return {"baseline": metrics(baseline["runs"]), "candidate": metrics(candidate["runs"]),
            "quality_verdict": "REVIEW_REQUIRED", "note": "Professional rubric approval and paired human judgments required"}
