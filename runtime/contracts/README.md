# P0.2 版本化执行协议

此模块提供九类协议的只读结构校验。独立执行器、工具执行、预算控制和记忆存储在后续节点实现。

## 安装与调用

在仓库根目录安装独立执行器依赖：

```sh
python -m pip install -r runtime/requirements.txt
```

```python
from runtime.contracts import schema_for, validate_payload
report = validate_payload("TaskInput@1.0", payload)
assert report["valid"], report["errors"]
schema = schema_for("TaskInput@1.0")
```

支持 `TaskInput`、`TaskContext`、`ToolCall`、`ToolResult`、`WorkflowState`、`SkillOutput`、`MemoryRecord`、`EvaluationResult` 和 `ErrorResponse`，标识符统一为 `Name@1.0`。字段类型、必填、枚举和嵌套对象的 canonical 定义集中在 `protocol.v1.json`。

## 数据约定

- `schema_version` 为协议版本；`workflow_version/tool_version/evaluator_version` 标识执行实现。来源哈希和既有产物 `vN` 各自保持独立。
- SourceRef 携带 URI、64 位小写 SHA-256、定位和带时区日期。URI 采用有 scheme 且无空白的形式；日期按明确校验规则接受完整年月日、时分秒和时区，日期值由 Python datetime 验证。引用解析、文件哈希核验在工具节点实现。
- 新协议的具名对象拒绝未知字段；ToolCall.arguments 为工具专属参数对象，后续 Tool Registry 使用各工具的 input_schema 再校验。EvaluationResult.scores 为命名数值指标。
- ToolResult.SUCCESS 必须携带 data_ref 与 output_hash；ERROR 必须携带 ErrorResponse。两个分支互斥。
- WorkflowState.phase 只描述执行阶段。Task.status 仍由现有项目 Runtime 管理；阶段转换合法性、revision 并发和预算执行在 Workflow 节点实现。
- SkillOutput.outcome 表达 EXECUTE/VERIFY/REUSE/BLOCKED 处理路径；产物的质量、审核和正式版本状态由后续业务流程确认。
- MemoryRecord 中的 scope 和 trust 是数据字段，访问控制、授权晋升和过期清理将在记忆模块执行。
- EvaluationResult 记录检查结果；总体结论与单项结果的聚合将在评测模块实现。

`validate_payload` 返回 `{valid, errors}`，错误包含 code/path/message。未知标识符或版本返回 SCHEMA_UNKNOWN；数据违约返回 SCHEMA_INVALID，path 使用以 `$` 开始的 JSON Pointer。校验不强制转换类型、不补默认值、不修改输入、不访问外部引用。

## 旧对象兼容

```python
from runtime.contracts.legacy import wrap_legacy, validate_legacy
envelope = wrap_legacy("combined", old_document)
report = validate_legacy(envelope)
```

兼容包装层版本为 `legacy-envelope/1.0`，仅含 schema_version/mode/payload。mode 保留 objects/profile/plan/combined。通过包装层结构检查后调用原有只读业务验证器，保留旧字段、错误码和原始 payload；包装错误使用 LEGACY_ENVELOPE_INVALID。wrap_legacy 对无效输入抛出含报告的 ValueError。

`compatibility_schema(object_name)` 从现有 dataclass、列表和枚举定义构造兼容 JSON Schema。旧字段原先无类型约束的部分保持开放；依赖闭包、READY、Gate、引用及其他语义检查仍由原 Validator 执行。该函数用于显式适配，不替换原有 CLI。

新协议语义变更须同步本说明、JSON Schema、错误合同与定向正负例；新增不兼容版本单独提供显式迁移，保留旧数据。现有 Skill 的合同同步链保持原约定。

## 验证

```sh
python -B -X utf8 ../AI-Manager-SOP-validation/validate.py --product . --suite runtime
```

本节点新增 6 项测试方法，使用 subTest 覆盖九类正例、全部必填字段、未知字段、未知版本、嵌套类型、日期、URI、枚举、数值边界、工具分支与兼容 roundtrip。验收仅证明结构与现有业务检查适配，不声明外部来源、业务质量或真实模型执行已获验证。
