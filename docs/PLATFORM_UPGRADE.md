# 平台工程升级说明（Harness · 效果工程 · Java MCP · 多端）

> 本次升级**不改变「Lumina 拾光：积极心理学 AI 情绪教练」的业务定位**，
> 目标是把 Agent 运行底座、LLM 效果工程化、业务后端一致性与客户端形态补齐到可生产落地水平。
>
> 配套文档：[API.md](./API.md) · [ARCHITECTURE.md](./ARCHITECTURE.md) · [PROJECT_STRUCTURE.md](./PROJECT_STRUCTURE.md) · [`../ai-harness/README.md`](../ai-harness/README.md)

---

## 1. 总体拓扑

```
微信小程序 / H5(手机模式)   ──HTTP/SSE──►  FastAPI (services/api)
                                              │
                            ┌─────────────────┼──────────────────────┐
                            ▼                 ▼                      ▼
                    Agent Harness      效果工程 Effect          CoachWorkflow
                 /v1/harness/*        /v1/effect/*            (业务工作流适配器)
                            │                 │                      │
                            └────────┬────────┘                      │
                                     ▼                               ▼
                       PostgreSQL + pgvector + Redis      Java MCP 业务服务
                                                           services/mcp-business
                                                               │        │
                                                               ▼        ▼
                                                           MySQL 8   RabbitMQ
```

- **通用 Agent 运行时与业务分离**：`services/api/app/harness` 只负责资源模型、状态机、
  事件日志、检查点、取消/重试/恢复、SSE 重放；业务步骤在 `app/agents/coach_workflow.py`。
- **业务逻辑由 Java 实现并提供 MCP 服务**：`services/mcp-business` 承载承诺（commitment）、
  咨询预约（booking）等业务状态机与一致性保障；Python 通过 MCP 协议调用。
- **客户端形态**：同一套 Taro 代码同时产出微信小程序与 H5（H5 以 480px 手机壳居中适配）。

---

## 2. Agent Harness（`/v1/harness/*`）

### 2.1 资源模型（PostgreSQL 表）

| 资源 | 表名 | 说明 |
| --- | --- | --- |
| Workspace | `agent_workspaces` | 所有者维度的工作区，未指定时自动创建 default 工作区 |
| Session | `agent_sessions` | 会话，归属某个 Workspace，记录 turn_count |
| Turn | `agent_turns` | 一次执行单元：状态、模式、输入/输出/错误、幂等键、重试链、截止时间 |
| Message | `agent_messages` | 用户与助手消息，含 sections / citations / safety / meta |
| ToolCall | `agent_tool_calls` | 工具调用记录：tool_name、provider、request/response、状态、耗时、幂等键 |
| Artifact | `agent_artifacts` | 结构化产物（如 `commitment.json`） |
| Event | `turn_events` | Turn 事件日志（自增 seq），SSE 重放的数据源 |
| Checkpoint | `turn_checkpoints` | 每步完成后的 `(step, state, next_step)`，用于断点恢复 |

### 2.2 Turn 状态机与事件

```
pending ──> running ──> succeeded
               │
               ├──> waiting_tool ──> running
               ├──> waiting_human ──> running
               ├──> failed ──> running    (resume)
               ├──> cancelled ──> running (resume)
               └──> timed_out ──> running (resume)
```

非法流转返回 `409 INVALID_TURN_TRANSITION`。

事件类型（SSE `event:` 同名，日志表字段 `event_type`）：

- Turn：`turn.created` / `turn.started` / `turn.resumed` / `turn.paused` / `turn.completed` /
  `turn.failed` / `turn.cancelled` / `turn.timed_out`
- 步骤：`step.started` / `step.completed` / `step.retrying`
- 消息与引用：`message.user` / `message.delta` / `message.completed` / `citations`
- 工具与产物：`tool_call.started` / `tool_call.completed` / `artifact.created`
- 人工审核：`human.review_required` / `human.decision`

### 2.3 REST + SSE 接口

所有接口位于 `/v1/harness`，鉴权头与现有业务一致（未带 token 时回落为 `dev` 用户）。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/workspaces` | 创建工作区 |
| GET | `/workspaces`、`/workspaces/{id}` | 列出 / 查询工作区 |
| POST | `/sessions` | 创建会话（`session_id` 可指定并具备幂等语义） |
| GET | `/sessions`、`/sessions/{id}` | 列出 / 查询会话 |
| GET | `/sessions/{id}/messages`、`/turns` | 会话下消息、Turn 列表 |
| POST | `/sessions/{id}/turns` | 创建并执行 Turn（`mode = sync / async / stream`） |
| GET | `/turns/{id}` | 查询 Turn 状态与输出 |
| POST | `/turns/{id}/cancel` | 请求取消（协作式取消 + 状态落库） |
| POST | `/turns/{id}/retry` | 新建重试 Turn（`retry_of` 指向原 Turn，可带 `input_patch`） |
| POST | `/turns/{id}/resume` | 从检查点恢复同一 Turn（failed/cancelled/timed_out/waiting_*） |
| POST | `/turns/{id}/human-decision` | 提交人工审核结论（approve/reject）并恢复执行 |
| GET | `/turns/{id}/messages`、`/tool-calls`、`/artifacts` | Turn 子资源 |
| GET | `/turns/{id}/events?after_seq=&limit=` | 事件日志分页查询 |
| GET | `/turns/{id}/trace` | 检查点、事件摘要、节点 trace、usage、检索诊断 |
| GET | `/turns/{id}/stream` | SSE 订阅；支持 `?after_seq=` 与 `Last-Event-ID` 续传重放 |

**关键语义**

- **幂等**：`Idempotency-Key` 请求头或 `body.idempotency_key`（按 session 维度唯一）；
  命中时直接返回已有 Turn（非流式响应 200，首次创建 201/202）。
- **三种模式**：
  - `sync`：请求内同步执行到终态（或 waiting_human）后返回 Turn 对象；
  - `async`：优先入 Redis 队列（`harness_queue_enabled`），队列不可用时自动回落进程内后台任务，返回 202；
  - `stream`：返回 `text/event-stream`，实时推送事件；支持断线后基于 seq 重放。
- **超时/取消/重试/恢复**：`timeout_seconds` 到期转为 `timed_out`；取消在步骤边界生效；
  `max_retries` 用于步骤级重试（产生 `step.retrying`）；`resume` 从最近检查点续跑，不重复已成功步骤。
- **流式输出**：`generate` 节点通过 contextvar 注入 sink，token 增量写成 `message.delta` 事件。
- **人工审核（HITL）**：业务工作流抛出 `PauseTurn` 后 Turn 进入 `waiting_human` 并写
  `human.review_required`，同时创建 `hitl_reviews` 记录；通过 `/turns/{id}/human-decision`
  或 `/v1/effect/hitl/reviews/{review_id}/resolve` 批准/驳回后恢复执行。

**配置项（`services/api/app/core/config.py`）**

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `HARNESS_DEFAULT_TIMEOUT_SECONDS` | `120` | 默认 Turn 超时 |
| `HARNESS_MAX_RETRIES` | `2` | 默认步骤最大重试次数 |
| `HARNESS_QUEUE_ENABLED` | `true` | async 模式是否使用 Redis 队列 |
| `HARNESS_QUEUE_KEY` | `lumina:harness:turns` | 队列键名 |
| `HARNESS_WORKER_CONCURRENCY` | `4` | 队列 worker 并发度 |
| `HARNESS_SSE_POLL_INTERVAL_MS` | `80` | SSE 轮询事件间隔 |
| `HARNESS_SSE_HEARTBEAT_SECONDS` | `10` | SSE 心跳间隔 |

### 2.4 工作流协议与 CoachWorkflow

`app/harness/workflow.py` 定义通用 `Workflow` 协议（`initial_state / first_step / next_step /
run_step / build_output`），通过注册表按 `workflow` 字段路由；Harness 不感知心理教练业务。

业务适配器 `app/agents/coach_workflow.py` 的步骤：

```
entry ──crisis?──> crisis ──> END
  └──> similar_cases ──> retrieve ──> generate ──> guard ──(失败且未超限)──┐
                                                       │                  │
                                                       ▼                  │
                                                    assess ──(HITL)──> PauseTurn(waiting_human)
                                                       │
                                                       ▼
                                                    action ──(auto_commit_action)──> commit_action
                                                       │                                │
                                                       └───────────────> reflect <──────┘
```

- `similar_cases`：检索相似高质量案例注入提示词；
- `assess`：规则 + LLM 结构化评估，计算置信度分级与标签，判断是否进入 HITL；
- `commit_action`：当 `auto_commit_action=true` 且非危机、有微行动时，通过 MCP 调用
  `create_commitment` 落库；生成 `ToolCall(provider=mcp)`、`commitment.json` Artifact 与
  `commit_action` trace；调用失败不阻断主回答。

---

## 3. LLM 效果工程化（`/v1/effect/*`）

### 3.1 标签体系

`packages/labels/taxonomy.yaml`（`GET /v1/effect/taxonomy` 可读取）定义统一维度：

- `intent`（意图）、`emotion`（主导情绪）、`topic`（话题域）、`risk`（风险等级）、
  `confidence_band`（置信度分级）、`response_quality`（回答质量标签）、`feedback_reason`（负反馈原因）；
- 附带置信度分档规则（high ≥ 0.80 / medium 0.55~0.80 / low < 0.55）与 HITL 触发规则。

### 3.2 数据集与离线评估

| 资产 | 路径 | 用途 |
| --- | --- | --- |
| 相似案例库 | `packages/datasets/similar_cases/cases.jsonl` | 案例 RAG（`POST /cases/seed` 导入） |
| 结构化评估集 | `packages/datasets/effect/assessment_cases.jsonl` | `POST /eval/assessment` 离线评估置信度/标签 |
| SFT 样本 | `packages/datasets/sft/coach_sft.jsonl` | `POST /sft/export` 导出（默认最低置信度 0.8） |

### 3.3 效果工程接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/taxonomy` | 标签体系 |
| GET / POST | `/cases` | 案例列表 / 新建 |
| POST | `/cases/seed` | 从 JSONL 导入相似案例 |
| POST | `/cases/search` | 相似案例检索（向量相似度 + top_k + 场景过滤） |
| GET | `/hitl/reviews`、`/hitl/stats` | 人工审核队列与统计 |
| POST | `/hitl/reviews/{review_id}/resolve` | 审核并恢复关联 Turn |
| GET / PUT | `/flags`、`/flags/{key}` | 灰度/功能开关列表与更新（rollout_percent / variants） |
| POST | `/flags/preview` | 预览指定用户的灰度分配结果 |
| GET | `/eval/analysis` | 效果分析（标签分布、置信度、HITL、反馈、成本等聚合） |
| POST | `/eval/assessment` | 运行结构化评估集 |
| POST | `/sft/export` | 导出高置信度对话为 SFT 数据 |
| GET | `/audit/{turn_id}` | Turn 全链路审计（消息、标签、置信度、相似案例、开关、MCP 产物、事件） |
| GET | `/config` | 当前效果工程关键参数 |

**结构化输出与置信度**：`app/effect/structured.py` 中 `CoachAssessment` 同时作为 Pydantic 契约与
LLM 结构化输出 schema；`rules_assessment` 提供零成本确定性基线，`assess_state` 在
`effect_structured_llm_enabled=true` 时叠加 LLM 语义评估，解析失败自动回退规则结果。
评估结果以 `confidence`、`confidence_band`、`tags`、`needs_human_review` 写入消息/输出/审计。

**配置项**

| 变量 | 默认值 |
| --- | --- |
| `EFFECT_TAXONOMY_PATH` | `packages/labels/taxonomy.yaml` |
| `EFFECT_SIMILAR_CASES_DATASET` | `packages/datasets/similar_cases/cases.jsonl` |
| `EFFECT_ASSESSMENT_DATASET` | `packages/datasets/effect/assessment_cases.jsonl` |
| `EFFECT_SIMILAR_CASES_TOP_K` | `2` |
| `EFFECT_SIMILAR_CASES_MIN_SIMILARITY` | `0.05` |
| `EFFECT_STRUCTURED_LLM_ENABLED` | `true` |
| `EFFECT_HITL_CONFIDENCE_THRESHOLD` | `0.55` |
| `EFFECT_SFT_MIN_CONFIDENCE` | `0.8` |
| `EFFECT_SFT_EXPORT_PATH` | `packages/datasets/sft/coach_sft.jsonl` |

新增数据表：`similar_cases`、`hitl_reviews`、`feature_flags`、`flag_assignments`。

---

## 4. Java MCP 业务服务（`services/mcp-business`）

Java 21 + Spring Boot 3.3.5，容器名 `lumina-mcp-business`，端口 `8090`，
Streamable HTTP endpoint `POST /mcp`（JSON-RPC 2.0），健康检查 `GET /healthz`。

### 4.1 MCP 协议支持

- `initialize`、`ping`、`tools/list`、`tools/call`、`resources/list`、`prompts/list`；
- `tools/call` 返回 `content` + `structuredContent` + `isError`；
- 成功响应按实体包裹（如 `{commitment:{...}, idempotentReplay:false}`、`{booking:{...}}`），
  业务错误返回 `structuredContent.error.{code,message}`。

### 4.2 工具清单（10 个）

| 工具 | 说明 |
| --- | --- |
| `create_commitment` | 创建微行动承诺（支持幂等键） |
| `update_commitment_status` | 承诺状态流转（乐观锁 version + 状态机校验） |
| `get_commitment` / `list_commitments` | 查询单个 / 列表（按用户与状态过滤） |
| `create_booking` | 创建咨询/倾诉预约（slotTime 校验不能早于当前时间） |
| `update_booking_status` | 预约状态流转 |
| `get_booking` / `list_bookings` | 查询单个 / 列表 |
| `reconcile_business_state` | 触发一次对账（过期承诺/预约批量置为 EXPIRED、Outbox 重投等） |
| `business_overview` | 业务总览（各状态计数、待处理 Outbox、最近对账） |

### 4.3 状态机

- 承诺 `CommitmentStatus`：`CREATED -> SCHEDULED -> IN_PROGRESS -> COMPLETED`；
  非终态可转 `CANCELLED / EXPIRED`；终态 `COMPLETED / CANCELLED / EXPIRED`。
- 预约 `BookingStatus`：`PENDING -> CONFIRMED -> COMPLETED`；
  `PENDING -> CANCELLED / EXPIRED`；`CONFIRMED -> CANCELLED / NO_SHOW`；
  终态 `COMPLETED / CANCELLED / NO_SHOW / EXPIRED`。
- 非法流转返回 `INVALID_TRANSITION`。

### 4.4 一致性与可靠性

- **幂等表** `idempotency_records(scope, idem_key, request_hash, response_json)`：
  同键同参返回原响应并标记 `idempotentReplay=true`；同键不同参返回 `IDEMPOTENCY_CONFLICT`。
- **乐观锁**：更新语句带 `WHERE id=? AND version=?`，冲突返回版本冲突错误。
- **Outbox 事务消息**：业务变更与 `outbox_events` 在同一事务写入；
  `OutboxPublisher` 定时扫描 PENDING 事件投递到 RabbitMQ TopicExchange
  `lumina.business.events`（审计队列 `lumina.business.audit` 绑定 `#`）；
  失败按退避重试，超限进入死信状态并记录 `last_error`。
- **对账**：`ReconciliationService` 定时与手动执行，清理过期承诺/预约并补投 Outbox，
  结果写入 `reconciliation_runs`（含 `trigger_source` 与 `report_json`）。

### 4.5 MySQL 表

`commitments`（用户承诺）、`consult_bookings`（咨询预约）、`idempotency_records`（幂等记录）、
`outbox_events`（Outbox 事件）、`reconciliation_runs`（对账执行记录）
（建表脚本 `services/mcp-business/src/main/resources/schema.sql`，启动时幂等执行，表与字段均带中文注释）。

### 4.6 Python 侧接入

- `app/mcp/client.py`：`McpBusinessClient`（JSON-RPC over httpx，超时与错误映射）；
- 配置：`MCP_BUSINESS_ENABLED`（默认 `false`，`.env.local` 中开启）、
  `MCP_BUSINESS_URL=http://localhost:8090/mcp`（compose 内为 `http://mcp-business:8090/mcp`）、
  `MCP_BUSINESS_TIMEOUT_SECONDS=5`；
- Docker Compose 新增服务：`mysql`（MySQL 8.4）、`rabbitmq`（3.13-management）、`mcp-business`；
  `mcp-business` 镜像构建阶段执行 `mvn package`（含 `StateMachineTest` 单元测试）。

---

## 5. 客户端：微信小程序 + H5（手机模式）

- 同一套 Taro 4 代码：
  - `npm run build:weapp` → `dist/weapp`（微信开发者工具导入 `apps/miniapp`）；
  - `npm run build:h5` → `dist/h5`，H5 适配手机模式：
    - `src/index.html` 提供移动端 viewport / theme-color / 标题，并动态修正根字号
      （按 `min(innerWidth, innerHeight, 480)` 计算，桌面宽屏也保持 480px 手机壳）；
    - `src/app.scss` 用 `/* #ifdef h5 */` 条件块（Taro 要求平台名小写 `h5`）为
      `.taro-tabbar__container` / `#app` / tabBar / panel 限宽 480px 居中，
      对话页高度适配底部 tabBar，隐藏空图标占位，修复按钮 `disabled="false"` 态样式；
    - `src/services/api.ts` 的 H5 流式分支使用 `fetch + ReadableStream` 解析 SSE；
    - `src/services/auth.ts` 在 H5 跳过 `Taro.login`，以游客态调用开发态登录；
    - `src/pages/chat/index.tsx` 流式去标签渲染、引用按标题去重、自动滚动到底部。
- 新增客户端支撑端点（`app/api/v1/misc.py`）：
  - `POST /v1/auth/wechat`：开发态根据 `code` 返回确定性 dev token（生产需替换为真实 code2Session）；
  - `POST /v1/track/events`：接收埋点事件并落日志。
- 本地预览：`python3 -m http.server 10086 --directory apps/miniapp/dist/h5`，浏览器访问
  `http://localhost:10086`（桌面端自动呈现 480px 手机壳）。

---

## 6. AI Coding Harness（`ai-harness/`）与业务分离

`ai-harness/` 存放**与业务无关**的 AI 编码工程资产：`rules/`（7 个通用规范）、
`commands/`（8 个单动作命令）、`skills/`（4 个方法论技能）、`agents/`（5 个角色）、
`workflows/`（5 个端到端流程）、`templates/`（4 个输出模板）。
业务规则/领域技能仍留在 `.qoder/` 与 `docs/`，冲突时业务红线优先。
详细边界与使用方式见 [`ai-harness/README.md`](../ai-harness/README.md)。

---

## 7. 本地启动与验证

### 7.1 启动依赖与 Java MCP 服务

```bash
docker compose up -d postgres redis es mysql rabbitmq
docker compose build mcp-business && docker compose up -d mcp-business
curl -s http://127.0.0.1:8090/healthz   # {"status":"ok","service":"lumina-mcp-business","tools":10}
```

### 7.2 启动 API 与 H5

```bash
# 后端（本地开发使用 .env.local：mock LLM/Embedding + MCP_BUSINESS_ENABLED=true）
cd services/api && PYTHONPATH=. nohup ../../.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 &
# 或使用仓库根目录 make dev-api

# H5 静态预览
python3 -m http.server 10086 --bind 0.0.0.0 --directory apps/miniapp/dist/h5
```

### 7.3 验证命令

```bash
# Python 静态检查 / 类型检查 / 单测
cd services/api && ../../.venv/bin/ruff check app tests \
  && ../../.venv/bin/mypy app \
  && ../../.venv/bin/pytest -q

# 小程序与 H5 类型检查与构建
cd apps/miniapp && npm run typecheck && npm run build:weapp && npm run build:h5

# Java 单测随镜像构建执行；也可在容器内单独跑
docker run --rm -v "$PWD/services/mcp-business":/build -w /build maven:3.9-eclipse-temurin-21 mvn -q test
```

### 7.4 已知限制与后续

- 本地 `.env.local` 开启 Mock LLM / Embedding 以便离线验证；接入真实模型时关闭 mock 并配置 API Key。
- `/v1/auth/wechat` 当前为开发态 token 实现，上线前需接入微信 `code2Session` 并替换为 JWT。
- Java MCP 服务的单测目前聚焦状态机与基础领域规则；数据库/消息链路通过集成 E2E 脚本验证。
- H5 产物为静态文件，生产部署建议通过 Nginx（见 `ops/docker/nginx.conf`）统一托管并配置 API 反代。
