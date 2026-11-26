# AI Product Copilot 本地执行器

可选的本地单用户执行模式：使用固定 Workflow、Schema、受控工具和现有项目 Runtime 完成 PRD 候选交付。命令在本仓库根目录运行，产品文件位于 `--root` 指定的工作区。现有 Skill 独立安装方式继续有效。

## 安装

Python 3.10+：

```sh
python -m pip install -r runtime/requirements.txt
python -B -X utf8 -m runtime --help
```

完整执行需要产品仓库已经由原 Skill 创建有效 Profile/Plan 并初始化 `.ai-product/`，且目标 Task 为下一个 READY Task。使用原入口完成初始化：

```sh
python -B -X utf8 skills/ai-product-development/scripts/project_runtime.py --root /path/to/product init --input initial-combined.yaml --project-id my-product
```

`initial-combined.yaml` 来自真实规划和现有 Validator，通过后再启动新执行器。机器测试使用已有 fixture，使用者应提供自己项目的规划。

## PRD 请求

在产品仓库保存 `request.json`。以下字段以实际项目内容替换：

```json
{
  "task": {
    "schema_version": "1.0",
    "project_id": "my-product",
    "task_id": "T1",
    "goal": "编写已选定版本切片的 PRD",
    "assignment_scope": {
      "mode": "PARTIAL_PROJECT",
      "requested_scope": ["PRD"],
      "excluded_scope": ["生产发布"],
      "expected_deliverables": ["版本化 PRD"],
      "ownership_boundary": ["当前产品工作区"]
    },
    "source_refs": [],
    "constraints": ["重要结论引用材料；未知项保留为假设"]
  },
  "references": [
    {"path": "materials/interviews.md", "sha256": "填写该文件实际的64位小写SHA256"}
  ],
  "brief": {
    "users": "目标用户",
    "problem": "已选择的问题",
    "outcome": "目标结果",
    "slice": "本次版本切片"
  },
  "budget": {
    "node_context_tokens": 30000,
    "task_total_tokens": 100000
  }
}
```

来源 URI/定位/时间可放入 `task.source_refs`；实际读取的工作区路径及哈希由 `references` 指定。Context Builder 核对读取时内容哈希，PRD 输出引用必须属于本次材料，正式提交再次检查来源与候选文件哈希。

当前 token 输入计量使用 UTF-8 字节保守估计，并把输出 Schema 纳入调用前预留。默认 12000 的上下文上限可能容纳不了完整中文方法和来源；示例显式配置 30000。该估计与供应商 tokenizer 存在差异；实际 usage 回填，超出预留会阻断后续执行。

### 离线核验现有候选

```sh
python -B -X utf8 -m runtime --root /path/to/product prd --input request.json --candidate candidate.json
```

候选结构见 `workflows/prd/prd.v1.json`。系统校验 Why/What/How、痛点—需求—验收关联、来源和版本，生成 Markdown 并进入 `WAITING_REVIEW`。

请求可配置 `mode: VERIFY | REUSE` 和 `baseline: existing-prd.json`。这两条路径核验已有资产并避免模型生成；专业复用结论仍由当前 Skill 与 owner 根据证据作出。

起草后的专业修订可在请求中增加 `baseline` 与 `review_feedback`。反馈对象含 reviewer、origin（AGENT/HUMAN）、baseline_sha256 和 findings；每条 finding 含 code、location、explanation、required_change。执行器先检查基线哈希，再把明确意见交给当前任务，保留事实/假设与待审核状态。反馈只描述修改要求，批准仍由原审核流程处理。

模型对照试验的入口和场景由私有验证仓库的 `evals/prd/` 维护。试验使用隔离材料并产生实际 API 费用。单次对照报告两个执行路径的观测结果，失败侧用量缺失时保留未知值。

### 模型起草

当前采用 DeepSeek V4.1 Flash。根据 2026-11-17 核对的[官方模型说明](https://api-docs.deepseek.com/quick_start/pricing/)，API 模型名为 `deepseek-flash`。本机配置 `DEEPSEEK_API_KEY`：

```sh
python -B -X utf8 -m runtime --root /path/to/product prd --input request.json --provider deepseek --model deepseek-flash --allow-network
```

DeepSeek 适配器固定调用 `api.deepseek.com/chat/completions`，使用 JSON Output 和非思考模式；返回对象继续执行本地 JSON Schema 与业务验证。[官方 JSON Output 文档](https://api-docs.deepseek.com/guides/json_mode/)说明了空白与截断返回，本适配器均明确拒绝。

网络访问显式开启，模型调用在有超时的独立子进程中执行。当前没有真实 API 验收结果；HTTP 格式、空白、截断和用量路径已有模拟测试。OpenAI 适配器保留为 `--provider openai`，读取 `OPENAI_API_KEY` 并调用 Responses API；默认使用 DeepSeek。

### 审核与提交

每次结果展示 run_id、receipt_id 和候选文件路径。指定责任人按原 Runtime 的 `review` 与必要的 `review-impact` 流程审核；审核回执来自实际用户。随后：

```sh
python -B -X utf8 -m runtime --root /path/to/product finalize RUN_ID --receipt RECEIPT_ID
```

若人工修改 JSON/Markdown，两份文件需表达同一份最新内容；重新生成验证回执并审核最新文件：

```sh
python -B -X utf8 -m runtime --root /path/to/product receipt --structured .ai-product/executor/candidates/RUN_ID/prd.json --rendered .ai-product/executor/candidates/RUN_ID/prd.md
```

旧回执因输出、来源或规则变化失效。正式产物提交复用原 Runtime 的审核记录和版本规则。对中断时状态不明的提交返回 OPERATION_UNCERTAIN，先核对 canonical 状态与 journal，避免重复执行或伪造成功。

## 状态与数据

```text
.ai-product/
├── profile.yaml / plan.yaml / registry/ / reviews/  # 现有权威状态
└── executor/
    ├── runs.sqlite        # 执行阶段、revision、预算、journal、验证回执
    ├── memory.sqlite      # 显式提供的对话及候选/已审核经验
    ├── candidates/        # 各 run 的候选 JSON/Markdown
    ├── tool-results/      # 有限工具结果
    └── trace.jsonl        # 脱敏事件与用量
```

SQLite 连接在事务结束或异常后显式关闭。单写者锁使用 OS 文件锁，进程退出会释放。旧 CLI 由可信本机用户操作，外部手工编辑与跨进程旧 CLI 并发需由使用者串行安排；新执行器会检查相关文件和规划变化。

## 记忆与上下文

- L1：显式保存的会话，关联 session/task，保留 30 天，优先近期内容与 pinned 约束，超量历史返回最多四条摘录及检索提示。
- L2：复用项目状态、执行 checkpoint 和工具结果归属索引；通过显式命令将到期且无引用的临时结果移入可恢复归档。
- L3：经验候选经 reviewer、验证来源及适用范围确认后晋升。按 user/project 过滤，再做 FTS5（缺失时词项匹配）、Top-K、去重和预算裁剪。

```sh
python -B -X utf8 -m runtime --root /path/to/product memory --user OWNER --project my-product list
python -B -X utf8 -m runtime --root /path/to/product memory --user OWNER --project my-product search --query 访谈
python -B -X utf8 -m runtime --root /path/to/product conversation --user OWNER --project my-product --session SESSION show
```

`memory` 提供 propose/show/approve/edit/invalidate/delete/cleanup。propose/edit/approve 从 `--input` JSON 读取字段，参数对应 MemoryStore 方法。`conversation save` 接受 `{task_id,messages}`；message 包含 role、content 和可选 pinned。加入 `prd --memory-user OWNER` 后按需检索已批准记忆；task.session_id 指定需检索的会话。

跨项目偏好通过用户显式选择的单条快照复用：

```sh
python -B -X utf8 -m runtime --root /path/to/source memory --user OWNER --project SOURCE show --id MEMORY_ID
python -B -X utf8 -m runtime --root /path/to/source memory --user OWNER --project SOURCE copy-preference --id MEMORY_ID --target-root /path/to/target --target-project TARGET --reviewer OWNER --approved-sha256 CONTENT_HASH
```

先查看完整内容、适用范围和 content_hash，选择确认为个人工作偏好的记录。命令要求两个已初始化项目、同一用户、不同项目、有效已批准 L3 记录及精确哈希。目标副本保持 CANDIDATE，完成目标项目 approve 后才参与检索，保留期不超过来源。复制仅包含选中内容、适用范围和转移来源记录。调用方负责实际用户身份及偏好分类确认；本地 CLI 使用可信操作系统用户权限。

副本是独立版本快照。来源后续修改、撤销或删除后，由用户在各目标项目查看、失效或删除对应副本；来源项目和 ID 保存在 provenance。此模式适合显式少量迁移，持续同步与集中撤销属于后续能力。

SQLite 中的本地作用域隔离属于应用约束；同一操作系统用户可以直接访问数据库。脱敏规则覆盖常见 key、Bearer 和邮箱模式，原始产品材料及访问权限仍需项目 owner 管理。候选执行日志只写注册元数据，不复制材料正文。

删除会清理受管记录、全文索引并压缩数据库。执行器不创建备份，用户自行复制的数据库和导出文件需单独删除。L1 摘录为机械预览，专业判断与决策以最新审核材料为准。

### L2 临时结果归档与恢复

```sh
python -B -X utf8 -m runtime --root /path/to/product l2-archive
python -B -X utf8 -m runtime --root /path/to/product l2-archive --retention-days 7 --apply
python -B -X utf8 -m runtime --root /path/to/product l2-restore .ai-product/executor/tool-results/FILE_ID.json
```

默认仅预览，`--apply` 执行移动。归档条件为：工具结果已登记 run 归属；执行和对应 canonical Task 均为 COMPLETED；完成时间和文件修改时间均超过保留期；内容哈希保持一致；受支持文本材料及项目 SQLite 记录中均未发现文件名或内容哈希引用。检索范围包含其他工具结果、诊断与归档文件；扫描超限或读取失败时停止移动。历史未登记结果、未知归属、待审任务、被引用及人工修改文件继续保留。

归档写入 `.ai-product/executor/l2-archive/`，journal 留在 runs.sqlite。中断意图显示于预览的 `pending_recovery`，再次应用前须逐项执行 `l2-restore` 对账。恢复检查原始哈希，遇到已有冲突内容时保留两份文件并报错。工具结果登记失败会返回可见错误；未登记诊断保留原始错误且继续留存。

归档保留原始内容并支持恢复。磁盘释放和隐私销毁需另行管理。本版引用扫描支持 UTF-8 Markdown/TXT/JSON/JSONL/YAML 及执行与记忆 SQLite 的文本记录；其他格式或外部系统中引用临时文件时，应先保留正式副本再执行归档。本地维护命令需与人工编辑、旧 CLI 串行安排。

## 预算与评测

预算默认：任务 48000 token、节点 12000、输出 6000、模型调用 3 次、执行步数 20、工具 16 次、任务 300 秒、单工具 15 秒、记忆 Top-K 8。格式修正最多一次，瞬时工具重试最多一次。

可配置 `max_cost_usd` 和带 version 的 `price: {input_per_million,output_per_million,version}`。金额上限要求提供单价；调用前以保守最高单价估算预留。供应商实际费用以账单为准；未配置价格的生产 trace 费用为 UNKNOWN，价格计算函数可独立使用。

```sh
python -B -X utf8 -m runtime --root /path/to/product evaluate --input observations.json
python -B -X utf8 -m runtime --root /path/to/product evaluate --input paired-results.json --compare
```

指标输入为 `{runs:[...]}`，字段参见 `evaluation.py`。比较输入为 `{baseline,candidate}`，两侧须具有相同 dataset_hash、model、budget_hash 和 case_ids。缺失的人工采用和费用观测返回空值。评价标准与固定八类场景见验证仓库的 `evals/prd/`。当前专业质量标记为 REVIEW_REQUIRED。

每条观测按 `contracts/evaluation-observation.v1.json` 进行运行时校验。新记录建议携带 `schema_version: "1.0"`，旧记录允许省略该字段。数值必须有限且非负，工具调用数和成功数成对提供且成功数不超过调用数；恢复成功要求实际尝试。`cost_usd`、`duration_ms` 和 `human_accepted` 可为 null，缺失观测保持未知。配对比较要求两侧各为每个 case_id 提供且仅提供一条观测；旧的空 runs 汇总需补齐原始样本后比较。原始证据保持原样，适配汇总应另存并注明来源。

缓存、弱模型路由、语义索引和外部业务系统适配保持后续按证据启用，先完成同模型、同输入、同预算的真实对照验收。

## 验证

真实项目试用可运行 `python -B -X utf8 -m runtime --root /path/to/product trial-review RUN_ID`，生成当前待审 PRD 的版本绑定交审包。试用指南位于同级验证仓库的 `docs/runtime-pilot-guide.md`。

```sh
python -B -X utf8 ../AI-Manager-SOP-validation/validate.py --product . --suite runtime
```

测试写入临时产品目录，使用合成材料、模拟 Provider 和 fixture 审核人，覆盖机器合同；真实专业质量和真人审核分别验收。
