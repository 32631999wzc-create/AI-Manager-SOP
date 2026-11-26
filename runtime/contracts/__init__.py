"""Read-only, local-only Draft 2020-12 protocol validation."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator, FormatChecker

PROTOCOLS = frozenset({"TaskInput", "TaskContext", "ToolCall", "ToolResult", "WorkflowState",
                       "SkillOutput", "MemoryRecord", "EvaluationResult", "ErrorResponse"})
FORMATS = FormatChecker()


@FORMATS.checks("date-time", raises=ValueError)
def _date_time(value):
    # Do not depend on optional jsonschema format extras for a required contract.
    if not isinstance(value, str):
        return True
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})", value):
        return False
    datetime.fromisoformat(value.upper().replace("Z", "+00:00"))
    return True


def schema_for(schema_id):
    """Return a fresh standalone schema. Identifiers use Name@1.0."""
    name, separator, version = schema_id.partition("@")
    if name not in PROTOCOLS or separator != "@" or version != "1.0":
        raise ValueError("unknown protocol or version: " + schema_id)
    document = json.loads(Path(__file__).with_name("protocol.v1.json").read_text(encoding="utf-8"))
    document["$ref"] = "#/$defs/" + name
    Draft202012Validator.check_schema(document)
    return document


def validate_payload(schema_id, payload):
    """Return stable errors without coercion, defaults, mutation or external reads."""
    try:
        schema = schema_for(schema_id)
    except ValueError as exc:
        return {"valid": False, "errors": [{"code": "SCHEMA_UNKNOWN", "path": "$", "message": str(exc)}]}
    errors = []
    for error in Draft202012Validator(schema, format_checker=FORMATS).iter_errors(deepcopy(payload)):
        path = "$" + "".join("/" + str(item).replace("~", "~0").replace("/", "~1") for item in error.absolute_path)
        errors.append({"code": "SCHEMA_INVALID", "path": path, "message": error.message})
    return {"valid": not errors, "errors": sorted(errors, key=lambda x: (x["path"], x["message"]))}
