"""OpenAI Responses REST adapter. Registration and network access are opt-in.

Reference: https://developers.openai.com/api/reference/resources/responses/methods/create
"""
import http.client
import json
import os

from runtime.tools.operations import ToolFailure


def generate(arguments, root):
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise ToolFailure("PROVIDER_NOT_CONFIGURED", "OPENAI_API_KEY is required", "INFRASTRUCTURE")
    connection = http.client.HTTPSConnection("api.openai.com", timeout=arguments["timeout_seconds"])
    request = {"model": arguments["model"], "input": arguments["input"], "store": False,
               "max_output_tokens": arguments["max_output_tokens"],
               "text": {"format": {"type": "json_schema", "name": "prd", "strict": True, "schema": arguments["output_schema"]}}}
    try:
        connection.request("POST", "/v1/responses", json.dumps(request),
                           {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = connection.getresponse()
        data = response.read(1048577)
        if len(data) > 1048576:
            raise ToolFailure("PROVIDER_OUTPUT_TOO_LARGE", "Provider response exceeds limit", "CONTRACT")
        if response.status != 200:
            raise ToolFailure("PROVIDER_HTTP_ERROR", "Provider HTTP " + str(response.status), "INFRASTRUCTURE",
                              response.status in {429, 500, 502, 503, 504})
        document = json.loads(data)
        if document.get("status") != "completed":
            raise ToolFailure("PROVIDER_INCOMPLETE", "Provider did not complete", "INFRASTRUCTURE")
        text = "".join(part["text"] for item in document.get("output", []) if item.get("type") == "message"
                       for part in item.get("content", []) if part.get("type") == "output_text")
        usage = document.get("usage", {})
        if not text or any(type(usage.get(k)) is not int or usage[k] < 0 for k in ("input_tokens", "output_tokens", "total_tokens")):
            raise ToolFailure("PROVIDER_CONTRACT_FAIL", "Provider output or usage is missing", "CONTRACT")
        return {"output": json.loads(text), "usage": {k: usage[k] for k in ("input_tokens", "output_tokens", "total_tokens")},
                "model": document.get("model", arguments["model"])}
    except (TimeoutError, OSError, http.client.HTTPException) as exc:
        raise ToolFailure("PROVIDER_TIMEOUT_OR_NETWORK", "Provider connection failed", "INFRASTRUCTURE", True) from exc
    finally:
        connection.close()
