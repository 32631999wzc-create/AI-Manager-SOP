"""Provider callable routed through the timed, permission-checked tool executor."""
import json
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname
import uuid

from runtime.tools import ExecutionPolicy, ToolExecutor, ToolSpec
from runtime.tools.builtins import obj, TEXT
from runtime.workflow.store import ExecutionError


def responses_provider(root, model, allow_network=False, provider="openai"):
    if not allow_network or not model.strip():
        raise ExecutionError("PROVIDER_PERMISSION_REQUIRED", "Explicit network consent and model required")
    if provider not in {"openai", "deepseek"}:
        raise ExecutionError("PROVIDER_UNSUPPORTED", "Provider must be openai or deepseek")
    executor = ToolExecutor()
    spec = ToolSpec("llm.generate", "Generate a structured PRD using configured OpenAI credentials",
        ("runtime.providers.deepseek:generate" if provider == "deepseek" else "runtime.providers.responses:generate"), obj({"model": TEXT, "input": TEXT, "output_schema": {"type": "object"},
            "max_output_tokens": {"type": "integer", "minimum": 1}, "timeout_seconds": {"type": "number", "exclusiveMinimum": 0}}),
        obj({"output": {}, "usage": obj({"input_tokens": {"type": "integer", "minimum": 0},
            "output_tokens": {"type": "integer", "minimum": 0}, "total_tokens": {"type": "integer", "minimum": 0}}), "model": TEXT}),
        permission_scope="network", timeout_ms=300000, max_attempts=1, max_output_bytes=1048576)
    executor.register(spec)
    owner = {"run_id": "provider"}
    def invoke(prompt, schema, budget):
        timeout = min(budget.task_timeout_seconds, budget.tool_timeout_seconds)
        policy = ExecutionPolicy(Path(root), frozenset({"llm.generate"}), frozenset({"network"}),
                                 timeout_ms=timeout * 1000, max_output_bytes=1048576, max_attempts=1)
        result = executor.execute_tool({"schema_version": "1.0", "call_id": uuid.uuid4().hex, "run_id": owner["run_id"],
            "tool_name": "llm.generate", "tool_version": "1.0", "timeout_ms": timeout * 1000,
            "arguments": {"model": model, "input": prompt, "output_schema": schema,
                          "max_output_tokens": budget.max_output_tokens, "timeout_seconds": timeout}}, policy)
        if result["status"] != "SUCCESS":
            error = ExecutionError(result["error"]["code"], result["error"]["message"], category=result["error"]["category"])
            error.details_ref = result["error"].get("details_ref")
            error.usage = None
            if error.details_ref:
                diagnostic_path = Path(url2pathname(urlparse(error.details_ref).path)).resolve()
                if diagnostic_path.is_relative_to(Path(root).resolve()):
                    try:
                        diagnostic = json.loads(diagnostic_path.read_text(encoding="utf-8"))
                        if diagnostic.get("usage_valid"):
                            error.usage = diagnostic["usage"]
                    except (OSError, ValueError, KeyError):
                        pass
            raise error
        path = Path(url2pathname(urlparse(result["data_ref"]["uri"]).path))
        return json.loads(path.read_text(encoding="utf-8"))
    def bind_run(run_id):
        owner["run_id"] = run_id
    invoke.bind_run = bind_run
    return invoke
