"""Application permission checks; child processes are timeout isolation, not an OS sandbox."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib
import json
import multiprocessing
import sqlite3
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname
import time
import uuid

from jsonschema import Draft202012Validator

from runtime.contracts import validate_payload
from runtime.telemetry import redact
from .operations import ToolFailure, workspace_path


@dataclass(frozen=True)
class ToolSpec:
    tool_name: str
    description: str
    handler: str
    input_schema: dict
    output_schema: dict
    permission_scope: str = "read"
    version: str = "1.0"
    timeout_ms: int = 5000
    max_attempts: int = 1
    max_output_bytes: int = 65536
    error_schema: str = "ErrorResponse@1.0"


@dataclass(frozen=True)
class ExecutionPolicy:
    root: Path
    allowed_tools: frozenset
    permissions: frozenset = frozenset({"read"})
    timeout_ms: int = 15000
    max_output_bytes: int = 65536
    max_attempts: int = 2


def _worker(connection, spec, arguments, root, limit):
    try:
        module, function = spec.handler.rsplit(":", 1)
        output = getattr(importlib.import_module(module), function)(arguments, root)
        errors = list(Draft202012Validator(spec.output_schema).iter_errors(output))
        if errors:
            raise ToolFailure("TOOL_OUTPUT_INVALID", "Tool output violates schema", "CONTRACT")
        encoded = json.dumps(output, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(encoded) > limit:
            raise ToolFailure("OUTPUT_TOO_LARGE", "Tool output exceeds limit", "CONTRACT")
        connection.send((True, encoded))
    except ToolFailure as exc:
        error = {"code": exc.code, "message": str(exc), "category": exc.category, "retryable": exc.retryable}
        if exc.diagnostics is not None:
            encoded = json.dumps(redact(exc.diagnostics), ensure_ascii=False, allow_nan=False).encode()
            if len(encoded) <= limit:
                try:
                    path = workspace_path(root, ".ai-product/executor/tool-errors/" + uuid.uuid4().hex + ".json")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as stream:
                        stream.write(encoded)
                    error["details_ref"] = path.as_uri()
                except (OSError, ToolFailure):
                    pass  # Preserve the original error if diagnostics cannot be stored.
        connection.send((False, error))
    except (ValueError, TypeError, UnicodeError, RecursionError, OSError, yaml_error()) as exc:
        connection.send((False, {"code": "TOOL_EXECUTION_ERROR", "message": type(exc).__name__,
                                 "category": "INFRASTRUCTURE", "retryable": False}))
    except Exception:
        connection.send((False, {"code": "TOOL_EXECUTION_ERROR", "message": "Worker failed", "category": "INFRASTRUCTURE", "retryable": False}))
    finally:
        connection.close()


def yaml_error():
    import yaml
    return yaml.YAMLError


class ToolExecutor:
    def __init__(self):
        self.registry = {}

    def register(self, spec):
        if spec.tool_name in self.registry:
            raise ValueError("Duplicate tool")
        if spec.timeout_ms < 1 or spec.max_attempts not in {1, 2} or spec.max_output_bytes < 1:
            raise ValueError("Invalid tool limits")
        Draft202012Validator.check_schema(spec.input_schema)
        Draft202012Validator.check_schema(spec.output_schema)
        # Registration is trusted application configuration, never model input.
        self.registry[spec.tool_name] = spec

    def execute_tool(self, call, policy):
        start = time.monotonic()
        call_id = call.get("call_id", "invalid") if isinstance(call, dict) else "invalid"

        def failure(code, message, category="INPUT", retryable=False, details_ref=None):
            result = {"schema_version": "1.0", "call_id": call_id, "status": "ERROR",
                    "duration_ms": (time.monotonic() - start) * 1000,
                    "error": {"schema_version": "1.0", "code": code, "message": message,
                              "category": category, "retryable": retryable}}
            if details_ref:
                result["error"]["details_ref"] = details_ref
            return result

        if not validate_payload("ToolCall@1.0", call)["valid"]:
            return failure("TOOL_CALL_INVALID", "Invalid ToolCall", "CONTRACT")
        spec = self.registry.get(call["tool_name"])
        if spec is None:
            return failure("TOOL_UNKNOWN", "Tool is not registered")
        if spec.tool_name not in policy.allowed_tools or spec.permission_scope not in policy.permissions:
            return failure("TOOL_DENIED", "Tool permission denied", "PERMISSION")
        if call["tool_version"] != spec.version:
            return failure("TOOL_VERSION_UNKNOWN", "Tool version mismatch", "CONTRACT")
        if list(Draft202012Validator(spec.input_schema).iter_errors(call["arguments"])):
            return failure("TOOL_ARGUMENT_INVALID", "Arguments violate tool schema", "CONTRACT")
        context = multiprocessing.get_context("spawn")
        timeout = min(call["timeout_ms"], spec.timeout_ms, policy.timeout_ms) / 1000
        limit = min(spec.max_output_bytes, policy.max_output_bytes)
        for attempt in range(min(spec.max_attempts, policy.max_attempts)):
            receive, send = context.Pipe(duplex=False)
            process = context.Process(target=_worker, args=(send, spec, call["arguments"], str(policy.root), limit))
            started = False
            try:
                process.start()
                started = True
                send.close()
                if not receive.poll(timeout):
                    return failure("TOOL_TIMEOUT", "Tool deadline exceeded", "INFRASTRUCTURE", True)
                try:
                    success, data = receive.recv()
                except EOFError:
                    return failure("TOOL_WORKER_LOST", "Worker exited without result", "INFRASTRUCTURE", True)
            except OSError:
                return failure("TOOL_START_FAILED", "Worker process could not start", "INFRASTRUCTURE", True)
            finally:
                send.close()
                receive.close()
                if started:
                    process.join(timeout=0.1)
                    if process.is_alive():
                        process.terminate()
                        process.join(timeout=1)
                    if process.is_alive():
                        process.kill()
                        process.join()
                process.close()
            if not success:
                if data.get("details_ref"):
                    from runtime.workflow.retention import register_result
                    try:
                        register_result(policy.root, call["run_id"], Path(url2pathname(urlparse(data["details_ref"]).path)))
                    except (OSError, ValueError, ToolFailure, sqlite3.Error):
                        pass  # Preserve original failure; unindexed diagnostics are never archived.
                if data["retryable"] and attempt + 1 < min(spec.max_attempts, policy.max_attempts):
                    continue
                return failure(**data)
            digest = hashlib.sha256(data).hexdigest()
            try:
                path = workspace_path(policy.root, ".ai-product/executor/tool-results/" + uuid.uuid4().hex + ".json")
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as stream:
                    stream.write(data)
                from runtime.workflow.retention import register_result
                register_result(policy.root, call["run_id"], path)
            except (ToolFailure, OSError, ValueError, sqlite3.Error):
                return failure("RESULT_STORE_FAILED", "Cannot persist tool result", "INFRASTRUCTURE")
            return {"schema_version": "1.0", "call_id": call_id, "status": "SUCCESS",
                    "duration_ms": (time.monotonic() - start) * 1000, "output_hash": digest,
                    "data_ref": {"uri": path.as_uri(), "sha256": digest, "locator": "$",
                                 "observed_at": datetime.now(timezone.utc).isoformat()}}
