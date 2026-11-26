"""Cross-industry PRD structure, traceability checks and deterministic rendering."""
import json
from pathlib import Path

from jsonschema import Draft202012Validator


def schema():
    return json.loads(Path(__file__).with_name("prd.v1.json").read_text(encoding="utf-8"))


def check_prd(payload):
    errors = [{"code": "PRD_SCHEMA_INVALID", "path": "$", "message": e.message}
              for e in Draft202012Validator(schema()).iter_errors(payload)]
    if errors:
        return {"valid": False, "errors": errors}
    sources = {s["path"] for s in payload["sources"]}
    pains = {p["id"] for p in payload["why"]["pains"]}
    requirements = payload["what"]["requirements"]
    ids = {r["id"] for r in requirements}
    def error(code, message):
        errors.append({"code": code, "path": "$", "message": message})
    if len(sources) != len(payload["sources"]) or len(pains) != len(payload["why"]["pains"]) or len(ids) != len(requirements):
        error("PRD_DUPLICATE_ID", "Source paths, pain IDs and requirement IDs must be unique")
    for pain in payload["why"]["pains"]:
        if not set(pain["source_paths"]) <= sources or (not pain["source_paths"] and not pain["assumption"]):
            error("PRD_SOURCE_INVALID", "Pain must reference a source or explicit assumption")
    covered_pains, accepted = set(), set()
    for requirement in requirements:
        covered_pains.update(requirement["pain_ids"])
        if not requirement["pain_ids"] or not set(requirement["pain_ids"]) <= pains:
            error("PRD_PAIN_UNKNOWN", "Requirement must trace to a known pain")
    if pains - covered_pains:
        error("PRD_PAIN_UNCOVERED", "Core pain has no mapped requirement")
    for case in payload["how"]["acceptance"]:
        accepted.update(case["requirement_ids"])
        if not case["requirement_ids"] or not set(case["requirement_ids"]) <= ids:
            error("PRD_ACCEPTANCE_UNKNOWN", "Acceptance references unknown requirements")
    if ids - accepted:
        error("PRD_ACCEPTANCE_MISSING", "Requirement lacks acceptance")
    return {"valid": not errors, "errors": errors}


def render_prd(document):
    lines = ["# " + document["title"], "", "> 待人工审核的候选版本", "", "## Why｜为什么做", "",
             "目标用户：" + document["why"]["users"], "问题：" + document["why"]["problem"],
             "目标：" + document["why"]["outcome"]]
    for pain in document["why"]["pains"]:
        lines += ["- " + pain["id"] + "：" + pain["description"] + "；来源：" + ", ".join(pain["source_paths"])
                  + ("；待验证假设" if pain["assumption"] else "")]
    lines += ["", "## What｜做什么", "", "范围：" + "; ".join(document["what"]["scope"]),
              "非目标：" + "; ".join(document["what"]["non_goals"])]
    lines += ["- 场景：" + s for s in document["what"]["scenarios"]]
    lines += ["- " + r["id"] + " [" + r["priority"] + "] " + r["behavior"] + "；痛点：" + ", ".join(r["pain_ids"])
              for r in document["what"]["requirements"]]
    lines += ["", "## How｜如何交付与验证", ""]
    lines += ["- 验收 " + ", ".join(c["requirement_ids"]) + "：" + c["criterion"] for c in document["how"]["acceptance"]]
    lines += ["- 依赖：" + d for d in document["how"]["dependencies"]]
    lines += ["- 观测：" + o for o in document["how"]["observations"]]
    lines += ["", "## 假设与开放项", ""] + ["- 假设：" + a for a in document["assumptions"]]
    lines += ["- " + q["question"] + "；Owner：" + q["owner"] + "；重开条件：" + q["trigger"] for q in document["open_questions"]]
    lines += ["", "## 来源", ""] + ["- " + s["path"] + " · SHA-256: " + s["sha256"] for s in document["sources"]]
    return "\n".join(lines) + "\n"
