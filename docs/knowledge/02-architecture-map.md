># 02 · 架构地图

> 目的：给出一张「文件级」的地图，改代码前先知道自己站在哪。
> 最后更新：2026-12-18

## 一、仓库全景

```
lumina/
├── services/api/          # 后端服务（Python 3.12 / FastAPI，AI/Agent 模块化单体）
│   ├── app/
│   │   ├── core/          # 配置、日志、错误
│   │   ├── db/            # 数据访问与会话（业务表 ORM + init_db/seed）
│   │   ├── llm/           # 模型网关、供应商适配、计费
│   │   ├── rag/           # 分块、检索、上下文组装
│   │   ├── agents/        # coach_workflow + 节点 + safety；graph.py 仅离线评测/调试
│   │   ├── harness/       # 通用 Agent Harness：模型/仓储/状态机/事件/运行时/队列/工作流协议
│   │   ├── effect/        # 效果工程：标签/案例/结构化评估/置信度/HITL/灰度/分析/SFT
│   │   ├── mcp/           # MCP 客户端（JSON-RPC over httpx，调 Java 业务服务）
│   │   ├── prompts/       # Prompt 注册表（加载 YAML）
│   │   ├── services/      # 旧用例编排（ChatService，已不在生产链路）
│   │   ├── api/v1/        # HTTP 路由：chat/harness/effect/journal/tools/misc/health
│   │   ├── schemas/       # Pydantic 契约（含 harness/effect）
│   │   ├── eval/          # 评测执行、指标、门禁
│   │   └── worker/        # 异步任务进程
│   └── tests/             # 单元测试（含流式过滤 / MCP 客户端）
├── services/mcp-business/ # Java 21 + Spring Boot 3.3 MCP 业务服务（端口 8090）
│   └── src/main/java/com/lumina/mcp/{mcp,service,domain,config,util}/
├── apps/miniapp/          # 微信小程序 + H5 手机模式（Taro 4 + React 18 + TS）
├── packages/
│   ├── prompts/system/    # 版本化 Prompt YAML
│   ├── knowledge/         # 心理学知识库（Markdown + frontmatter）
│   ├── labels/            # 效果工程标签体系（taxonomy.yaml）
│   ├── datasets/          # golden / similar_cases / effect / sft
│   └── models/            # 微调数据构造与训练脚本
├── ops/                   # 镜像、编排、监控、脚本
├── ai-harness/            # 与业务无关的 AI 编码工程资产
├── docs/                  # 产品与技术文档（含 PLATFORM_UPGRADE.md）
├── docs/knowledge/        # 本知识库
└── .qoder/                # 业务相关的 AI 助手技能与规则
```

## 二、分层与依赖方向

```
api/v1 ──► harness / effect / services ──► agents/coach_workflow ──► {llm, rag, prompts} ──► core
   │              │                               │                         │
   │              └───────────────────────────────┴────────────────────────► db
   │
Python 业务逻辑 ──MCP(JSON-RPC)──► services/mcp-business ──► MySQL 8 / RabbitMQ
```

**依赖只能从上往下**，禁止反向导入：

| 禁止 | 原因 | 正确做法 |
| --- | --- | --- |
| `agents/` 导入 `api/v1/` | 领域层依赖传输层，换协议就要改领域逻辑 | 领域层返回纯数据结构，路由层负责序列化 |
| `rag/` 导入 `agents/` | 检索层被编排逻辑污染，无法单独评测 | 检索层只接收 query，返回 chunks |
| `llm/` 导入 `db/` | 网关被存储细节绑死，难以做 mock 测试 | 需要落库时由调用方（nodes）做 |
| `harness/` 直接依赖具体业务节点 | 通用 Harness 必须与业务工作流解耦 | 通过 `Workflow` 协议注入；仅 `workflow.py` 注册表懒加载默认 `CoachWorkflow` |
| Python 业务代码直连 MySQL | Java 业务服务是业务一致性的唯一入口 | 只经 `app/mcp/client.py` 调用 MCP 工具 |
| 任何层导入 `core.config` 之外的具体实现 | 硬编码依赖 | 通过 `core.config.settings` 读取配置 |

> 旧编排 `services/chat_service.py` 里用**局部 import**（函数体内 `from sqlalchemy import text`）是有意为之：避免模块级加载重量依赖，也方便测试时替换。
> `app/effect` 为 HITL 恢复 Turn 会调用 `app/harness` 的 repository/runner——属于效果工程对 Harness 运行时的受控依赖。

## 三、一次对话的完整链路

### 生产主链路：`/v1/harness/*` 与兼容入口 `/v1/chat/*`

`/v1/harness/*` 暴露完整资源模型；旧客户端调用的 `/v1/chat/*`（stream / messages）是 Harness 兼容层：创建同样的 Harness Turn（workflow=coach），并把 `turn_events` 翻译回旧 SSE 协议。两条入口底层都运行 `CoachWorkflow`。

| 步 | 位置 | 职责 | 关键点 |
| --- | --- | --- | --- |
| 1 | `api/v1/harness.py` / `api/v1/chat.py` | 鉴权、参数校验、创建入口 | 资源/幂等/Turn 创建；`/v1/chat/*` 自动准备默认 Workspace+Session |
| 2 | `harness/runner.py` | 受理并执行 Turn | 幂等键去重、deadline、取消标记；sync/async/stream 三模式；`_claim` 完成 `pending→running` |
| 3 | `harness/state_machine.py` | 状态机流转 | `pending → running → waiting_tool/waiting_human → succeeded/failed/cancelled/timed_out` |
| 4 | `harness/workflow.py::get_workflow` | 取业务工作流 | 默认懒加载 `CoachWorkflow`；async 模式经 `harness/queue.py`（Redis list）调度，Redis 不可用回退进程内 |
| 5 | `agents/coach_workflow.py` | 编排业务步骤 | `entry → crisis（命中即结束）` 或 `similar_cases → retrieve → generate → guard（失败回环一次）→ assess（可 HITL 挂起）→ action → commit_action（可选）→ reflect`，节点复用 `agents/nodes.py` |
| 6 | `effect/` | 效果与治理 | 案例检索、结构化评估/置信度、灰度分桶；低置信/高风险/guard_flags 生成 `hitl_reviews` 挂起 `waiting_human` |
| 7 | `mcp/client.py` | 调 Java 业务工具 | `commit_action` 开启时经 MCP `create_commitment`；记录 `agent_tool_calls` / `agent_artifacts` |
| 8 | `harness/events.py` + `repository.py` | 事件与检查点 | 每步写 `turn_events`（append-only）与 `turn_checkpoints`（state+next_step），支撑 SSE 重放、重试与断点恢复 |
| 9 | `harness/runner.py` | 结果落库 | 写 `agent_messages` / `agent_artifacts`，更新 Turn 状态与输出（失败可重试/取消/人工审核恢复） |

> `/v1/chat/*` 兼容层细节见 `app/api/v1/chat.py`；`/v1/harness/*` 直接支持 HITL/重试/断点恢复/SSE 重放。
> HITL 审核结论经 `app/effect/hitl.py` 调用 Harness 运行时从检查点恢复 Turn。

### 离线评测 / 本地调试链路：LangGraph 图（非生产）

`app/eval/runner.py` 在 `use_llm=True` 时直接调用 `agents/graph.py::get_graph().ainvoke(state)`，用于黄金集离线评测；`ChatService` 保留但不在生产请求链路上。

| 步 | 位置 | 职责 | 关键点 |
| --- | --- | --- | --- |
| 1 | `eval/runner.py` + `agents/state.py::make_initial_state` | 构造评测 State | 输入来自 `packages/datasets/golden/*.jsonl` |
| 2 | `agents/graph.py` | LangGraph 编排 | 单例编译；节点直接复用 `agents/nodes.py` |
| 3 | `agents/nodes.py::entry_node` | 意图识别 + 安全检测 | **安全检测最先执行** |
| 4 | `agents/graph.py::_route_from_entry` | 危机短路路由 | 危机 → `crisis_node` → END |
| 5 | `agents/nodes.py::retrieve_node` | 混合检索 | 向量 + BM25 + RRF + 重排 |
| 6 | `agents/nodes.py::generate_node` | 渲染 Prompt、调用网关 | 四段式输出 |
| 7 | `agents/nodes.py::guard_node` + `_route_from_guard` | 输出守卫 + 回环 | 诊断词 / 引用缺失 / 提示注入；最多重试 1 次 |
| 8 | `agents/nodes.py::action_node` / `reflect_node` | 微行动 + trace/usage | ≤5 分钟动作；汇总 usage/trace（最终落库由生产 runner 负责） |
| 9 | `eval/metrics.py` + `eval/gate.py` | 指标与门禁 | 与 baseline 对比，跌超阈值阻断 |

> 本地排查生产链路优先用 `GET /v1/harness/turns/{id}/trace`、`/events` 或 `/stream`；LangGraph 直连仅用于离线评测与节点级调试。

### 状态对象 `CoachState`

定义在 `agents/state.py`，关键字段：

| 字段 | 含义 | 谁写 |
| --- | --- | --- |
| `query` / `history` / `emotion_context` / `user_profile` | 本轮输入与上下文 | `CoachWorkflow.initial_state`（或离线 `make_initial_state`） |
| `tool_id` / `tool_focus` | 首页工具上下文 | 初始 |
| `flag_assignments` | 本 Turn 的灰度分桶结果 | `initial_state`（`effect.flags`） |
| `intent` | 意图枚举（含 `CRISIS` / `MEDICAL`） | entry |
| `similar_cases` | 相似案例参考 | similar_cases |
| `citations` / `retrieved_chunks` / `search_diagnostics` | 检索结果与诊断 | retrieve |
| `answer` / `sections` | 最终回答与四段式解析 | generate |
| `assessment` / `confidence` / `confidence_band` / `tags` | 结构化评估与置信度 | assess |
| `hitl` | 人工审核状态（not_required / approved / rejected） | assess |
| `micro_action` | 微行动 | action |
| `commitment` / `tool_calls` | Java MCP 承诺与工具调用记录 | commit_action |
| `usage` / `cost_cny` / `prompt_version` | 用量、成本、Prompt 版本 | 多节点累加 |
| `retry_count` | guard 回环次数 | `CoachWorkflow.next_step` |
| `safety` / `guard_flags` | 安全判定与守卫问题数 | entry / guard |
| `trace` | 每步耗时与摘要 | 各步骤追加 |

## 四、关键组件定位

| 组件 | 文件 | 什么时候需要改它 |
| --- | --- | --- |
| 模型网关 | `app/llm/gateway.py` | 换供应商、加缓存策略、改重试/熔断 |
| 供应商适配 | `app/llm/provider.py` | 接入新的 OpenAI 兼容端点 |
| 计费 | `app/llm/pricing.py` | 模型价格变化、加新模型 |
| 检索管线 | `app/rag/retriever.py` | 改融合策略、加重排、改召回数量 |
| 分块 | `app/rag/chunking.py` | 改切分粒度、父子块比例 |
| 上下文组装 | `app/rag/context.py` | 改情绪摘要与引用拼装 |
| 安全检测 | `app/agents/safety.py` | 加规则、调整阈值、危机话术更新 |
| Prompt 注册 | `app/prompts/registry.py` | 加模板变量、改渲染策略 |
| 评测执行 | `app/eval/runner.py` | 加评测类型、改数据集加载 |
| 评测指标 | `app/eval/metrics.py` | 加指标、改确定性检查规则 |
| 门禁 | `app/eval/gate.py` | 改阈值、改只升不降规则 |
| 评测报告 | `app/eval/report.py` | 改报告渲染格式、增加报告维度 |
| 异步任务 | `app/worker/main.py` | 新增定时或队列任务 |
| Harness 运行时 | `app/harness/runner.py`、`runtime.py`、`state_machine.py` | 改 Turn 生命周期、幂等、取消/重试/恢复 |
| Harness 事件与检查点 | `app/harness/events.py`、`repository.py`、`models.py` | 改 SSE 事件、重放、断点恢复 |
| Harness 队列/工作流协议 | `app/harness/queue.py`、`workflow.py` | 接异步队列、注册新 Workflow |
| 业务工作流 | `app/agents/coach_workflow.py` | 改生产对话步骤（案例/评估/HITL/MCP 承诺） |
| MCP 客户端 | `app/mcp/client.py` | 改 JSON-RPC 调用、超时与错误映射 |
| 效果工程 | `app/effect/` | 改标签、案例、结构化评估、置信度、HITL、灰度、分析、SFT 导出 |
| Java MCP 业务服务 | `services/mcp-business/src/main/java/com/lumina/mcp/` | 加业务工具、改状态机/幂等/Outbox/对账 |
| 标签体系 | `packages/labels/taxonomy.yaml` | 加/改业务标签、场景、风险分级 |
| 客户端 H5 适配 | `apps/miniapp/src/index.html`、`app.scss`、`config/index.ts` | 改 H5 手机壳、流式分支与构建配置 |

## 五、环境与编排

| 文件 | 作用 |
| --- | --- |
| `.env.example` | 全部配置项的样例，**改配置项必须同步这里** |
| `docker-compose.yml` | 开发编排：postgres/redis/mysql/rabbitmq/mcp-business/api/worker，`profiles` 控制可选服务 |
| `docker-compose.prod.yml` | 生产编排：强制密码、限制资源、只暴露 nginx |
| `Makefile` | 所有常用命令的统一入口（`make init` 只拉起 postgres + redis） |
| `ops/docker/api.Dockerfile` | Python API/Worker 镜像，三阶段构建，非 root 运行 |
| `services/mcp-business/Dockerfile` | Java MCP 服务镜像，构建期执行 `mvn -q -B package`（含状态机测试） |
| `ops/scripts/deploy.sh` | 部署（构建→迁移→启动→健康→冒烟→失败回滚） |
| `ops/scripts/rollback.sh` | 回滚（代码 + 可选数据库） |
| `ops/scripts/smoke.sh` | 冒烟测试，含危机场景断言 |

### 常用 Profiles

```bash
docker compose --profile search up -d          # 启用 Elasticsearch
docker compose --profile quickwit up -d        # 启用 Quickwit（轻量 BM25）
docker compose --profile observability up -d   # 启用 Prometheus / Grafana / OTel
docker compose --profile local-models up -d    # 启用本地嵌入与 vLLM
docker compose --profile prod up -d            # 启用 Nginx 生产叠加（TLS/限流）
docker compose up -d --build mcp-business      # 业务服务：连同 MySQL/RabbitMQ 一起拉起
```

前端多端：小程序 `cd apps/miniapp && npm run dev:weapp`；H5 手机模式 `npm run build:h5` 后用静态服务器预览（480px 壳 + 开发态游客登录）。

## 六、扩展点：新增一个功能要动哪些文件

以「新增一种意图类型」为例：

1. `agents/state.py` — 意图枚举加一项
2. `agents/safety.py` — 如需专属安全规则则加
3. `agents/nodes.py` — entry 的意图识别加分支
4. `agents/coach_workflow.py` — 同步 `next_step` / `run_step`（生产步骤）
5. `agents/graph.py` — 离线评测图如需新节点则加边
6. `prompts/system/*.yaml` — 加对应 Prompt
7. `packages/datasets/golden/` — 补评测用例
8. `app/eval/metrics.py` — 如需新指标则加
9. `docs/API.md` / `docs/ARCHITECTURE.md` — 同步文档

### 扩展：平台升级模块

- Harness 新能力：`app/harness/`（状态机/runner/events/queue）+ `app/api/v1/harness.py` + `tests/`
- 业务工作流步骤：`app/agents/coach_workflow.py`（节点复用 `app/agents/nodes.py`）
- 效果工程：`packages/labels/taxonomy.yaml`、`app/effect/`、`app/api/v1/effect.py`
- Java 业务工具：`services/mcp-business/src/main/java/com/lumina/mcp/`（工具注册、服务、状态机、schema.sql）
- 多端适配：`apps/miniapp/src/index.html`、`app.scss`、`config/index.ts`
- 平台升级总览：[`docs/PLATFORM_UPGRADE.md`](../PLATFORM_UPGRADE.md)

完整流程见 [`docs/SOP.md`](../SOP.md) 的 SOP-2。

> 本篇给的是「模块级」地图。需要**每个目录与文件具体是干啥的**、
> 以及完整目录树与架构图时，看 [`docs/PROJECT_STRUCTURE.md`](../PROJECT_STRUCTURE.md)。
