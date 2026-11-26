"""Explicit versioned envelope for legacy objects; canonical payloads stay intact."""
from copy import deepcopy
from dataclasses import fields
import importlib
import importlib.util
from pathlib import Path
import sys

from jsonschema import Draft202012Validator


def _validator():
    name = "_copilot_legacy_validation"
    if name not in sys.modules:
        path = Path(__file__).resolve().parents[2] / "skills/ai-product-development/scripts/runtime_validation"
        spec = importlib.util.spec_from_file_location(name, path / "__init__.py", submodule_search_locations=[str(path)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return importlib.import_module(name + ".validators")


def compatibility_schema(object_name):
    """Model current field/list/enum boundaries; unconstrained legacy fields stay open."""
    validator = _validator()
    if object_name not in validator.OBJECT_MODELS:
        raise ValueError("unknown legacy object: " + object_name)
    properties = {field.name: {} for field in fields(validator.OBJECT_MODELS[object_name])}
    for field in validator.LIST_FIELDS.get(object_name, set()):
        properties[field] = {"type": "array"}
    for key, values in validator.ENUMS.items():
        name, field = key.split(".")
        if name == object_name:
            properties[field] = {"enum": sorted(values)}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
            "additionalProperties": False, "required": list(properties), "properties": properties}


def validate_legacy(envelope):
    schema = {"type": "object", "additionalProperties": False,
              "required": ["schema_version", "mode", "payload"],
              "properties": {"schema_version": {"const": "legacy-envelope/1.0"},
                             "mode": {"enum": ["objects", "profile", "plan", "combined"]},
                             "payload": {"type": "object"}}}
    errors = [{"code": "LEGACY_ENVELOPE_INVALID", "path": "$", "message": e.message}
              for e in Draft202012Validator(schema).iter_errors(envelope)]
    if not errors:
        errors = [e.as_dict() for e in _validator().validate_document(deepcopy(envelope["payload"]), envelope["mode"])]
    return {"valid": not errors, "errors": errors}


def wrap_legacy(mode, payload):
    envelope = {"schema_version": "legacy-envelope/1.0", "mode": mode, "payload": deepcopy(payload)}
    report = validate_legacy(envelope)
    if not report["valid"]:
        raise ValueError(report)
    return envelope
