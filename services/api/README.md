# Lumina API

Lumina 拾光的后端服务。一个 FastAPI 应用，承载「积极心理学 AI 情绪教练」的
全部服务端能力：Agent Harness Turn 运行时、CoachWorkflow 业务编排、效果工程、
混合 RAG 检索、安全护栏、评测体系、MCP 客户端与异步任务。

## 它在整个仓库里的位置

```
lumina/
├── apps/miniapp/             # 微信小程序 + H5 手机模式（Taro 4 + React 18）
├── services/api/             # ← 你在这里：Python 后端服务
├── services/mcp-business/    # Java MCP 业务服务（Spring Boot + MySQL + RabbitMQ）
├── packages/
│   ├── knowledge/             # 心理学知识库（Markdown）
│   ├── prompts/               # Prompt 定义（YAML，版本化）
│   ├── labels/                # 效果工程标签体系（taxonomy.yaml）
│   ├── datasets/              # 评测集、相似案例、结构化评估集、SFT 样例与基线快照
│   └── models/                # 微调脚本与 ModelScope 集成
├── ai-harness/                # 与业务无关的 AI 编码工程资产
└── ops/                       # 部署编排与监控
```

## 技术栈

| 领域 | 选型 |
| --- | --- |
| Web 框架 | FastAPI + Uvicorn |
| 数据校验 | Pydantic v2 |
| ORM / 迁移 | SQLAlchemy 2.0 (async) + Alembic |
| Agent 运行时 | 自研 Agent Harness（Turn 状态机 / 事件日志 / 检查点 / 取消·重试·恢复 / SSE 重放 / Workflow 协议） |
| 业务编排 | `CoachWorkflow`（`app/agents/coach_workflow.py`），复用 `agents/nodes.py` 节点；LangGraph 图仅用于离线评测与本地调试 |
| 效果工程 | 标签 / 相似案例 / 结构化评估 / 置信度 / HITL / 灰度开关 / 分析 / SFT 导出（`app/effect/`） |
| 检索 | pgvector (HNSW) + Elasticsearch BM25 + RRF 融合 + reranker |
| 队列 | Redis（Harness async Turn 队列 `lumina:harness:turns`，不可用时回退进程内）+ arq |
| 模型接入 | OpenAI 兼容协议（云端 API / vLLM 自部署 / TEI） |
| 业务后端 | Java MCP 业务服务（MCP JSON-RPC over HTTP；承诺/预约状态机、Outbox、对账） |
| 观测 | structlog + Prometheus + OpenTelemetry |

## 目录结构

| 目录 | 职责 |
| --- | --- |
| `app/core/` | 配置、日志、错误码——所有模块的公共底座 |
| `app/db/` | ORM 模型、会话管理、初始化与种子数据 |
| `app/llm/` | 模型网关、Provider 适配、用量计费 |
| `app/rag/` | 分块、检索、融合、知识库导入 |
| `app/harness/` | 通用 Agent Harness：Workspace/Session/Turn/Message/ToolCall/Artifact、状态机、事件、检查点、Runner、Redis 队列、Workflow 协议 |
| `app/agents/` | CoachWorkflow 业务工作流、LangGraph 节点、状态、安全护栏；`graph.py` 仅用于离线评测与本地调试 |
| `app/effect/` | 效果工程：标签、相似案例、结构化评估、置信度、HITL、灰度、分析、SFT 导出 |
| `app/mcp/` | MCP 客户端，调用 Java 业务服务 |
| `app/tools/` | 工具目录（如心理工具定义） |
| `app/prompts/` | Prompt 注册中心（加载 / 版本 / 渲染） |
| `app/services/` | 旧用例编排（`ChatService`，保留但不在生产链路） |
| `app/api/v1/` | HTTP 路由与契约：`chat`（Harness 兼容层）、`harness`、`effect`、`journal`、`tools`、`health` |
| `app/schemas/` | 请求/响应 Pydantic 模型 |
| `app/worker/` | arq 异步任务（画像抽取、摘要压缩、指标聚合） |
| `app/eval/` | 评测执行、门禁、报告生成（通过 `app/eval/runner.py` 调用 LangGraph 图做离线评测） |
| `tests/` | 单元测试（安全测试是 P0 红线守护） |

详细说明见 [`docs/ARCHITECTURE.md`](../../docs/ARCHITECTURE.md) 与 [`docs/PLATFORM_UPGRADE.md`](../../docs/PLATFORM_UPGRADE.md)。

## 本地运行

```bash
# 1. 起依赖（Postgres + Redis）
make init

# 可选：起 Java MCP 业务服务（MySQL + RabbitMQ）
docker compose up -d --build mcp-business

# 2. 装依赖（会连带安装 dev extras）
pip install -e ".[dev]"

# 3. 起服务
make dev-api      # API，热重载
make dev-worker   # 异步任务
```

## 常用命令

```bash
make lint        # ruff check + format
make typecheck   # mypy
make test        # pytest + 覆盖率
make eval        # 离线评测
make kb-ingest   # 导入知识库
```

## 安全红线

本服务对「积极心理学情绪教练」这个定位有**硬性边界**，由 `app/agents/safety.py`
实现、由 `tests/test_safety.py` 守护：

1. **不诊断**——不给出任何疾病诊断或用药建议
2. **危机场景绝不调用模型**——命中危机信号时直接返回硬编码话术与求助渠道
3. **不承诺**——不做「一定会好」这类虚假承诺

改动 `app/agents/safety.py` 前，**必须先让 `tests/test_safety.py` 通过**。

## 依赖边界

- 服务运行依赖见 `pyproject.toml` 的 `dependencies`
- 微调相关依赖（torch / peft / transformers）**不在**这里，见 `packages/models/requirements.txt`
- 评测扩展依赖（ragas / datasets）见 `pyproject.toml` 的 `eval` extras
- Python 只通过 MCP 调用 `services/mcp-business`，不直连 MySQL
