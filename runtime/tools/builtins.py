"""Initial read-only catalog; writes require a separate explicit adapter."""
from .executor import ToolExecutor, ToolSpec


def obj(properties, required=None):
    return {"type": "object", "additionalProperties": False,
            "properties": properties, "required": list(properties) if required is None else required}


TEXT = {"type": "string", "minLength": 1}
READ_INPUT = obj({"path": TEXT, "max_bytes": {"type": "integer", "minimum": 1, "maximum": 32768}}, ["path"])


def default_executor():
    executor = ToolExecutor()
    definitions = [
        ("workspace.read", "读取工作区 UTF-8 文件并记录哈希", "read", READ_INPUT,
         obj({"path": TEXT, "sha256": TEXT, "text": {"type": "string"}})),
        ("document.parse", "解析 md/txt/json/yaml 文件", "parse", READ_INPUT,
         obj({"path": TEXT, "sha256": TEXT, "value": {}})),
        ("workspace.search", "在显式路径列表中进行字面检索", "search",
         obj({"paths": {"type": "array", "minItems": 1, "maxItems": 32, "items": TEXT}, "query": TEXT,
              "max_matches": {"type": "integer", "minimum": 1, "maximum": 100}}, ["paths", "query"]),
         obj({"matches": {"type": "array", "items": obj({"path": TEXT, "line": {"type": "integer", "minimum": 1},
                                                             "text": {"type": "string"}})}, "truncated": {"type": "boolean"}})),
        ("artifact.diff", "比较两份已存在的工作区文档", "diff", obj({"before": TEXT, "after": TEXT}),
         obj({"diff": {"type": "string"}})),
        ("contract.validate", "校验版本化协议", "validate", obj({"schema_id": TEXT, "payload": {}}),
         obj({"valid": {"type": "boolean"}, "errors": {"type": "array"}})),
    ]
    for name, description, handler, inputs, outputs in definitions:
        executor.register(ToolSpec(name, description, "runtime.tools.operations:" + handler, inputs, outputs))
    return executor
