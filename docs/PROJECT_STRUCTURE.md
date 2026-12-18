# 项目结构说明

> 本文档回答三个问题：**这个仓库长什么样**、**每个文件和目录是干啥的**、**我要改 X 该动哪里**。
>
> 约定：所有目录树中，`#` 后面的文字是**该文件/目录的职责**。

---

## 1. 一句话概览

Lumina 拾光是一个**积极心理学 AI 情绪教练**微信小程序。服务端采用**模块化单体**架构：
单体部署（省资源、易运维），但内部按职责分层（可演进到微服务）。

**技术栈一句话**：FastAPI + 自研 Agent Harness（Turn 运行时 / Workflow 协议）+ LangGraph（离线评测与节点复用）+ 混合 RAG（pgvector + BM25 + RRF）+ Redis/arq + Java MCP 业务服务（Spring Boot + MySQL + RabbitMQ）+ OpenTelemetry；
客户端为 Taro 微信小程序 + H5 手机模式；模型侧走「云端 API 为主 + 本地微调模型自部署」的混合供给。

**仓库规模**：约 300 个文件（不含依赖与构建产物）。

---

## 2. 分层架构图

```
┌──────────────────────────────────────────────────────────────────────┐
│  接入层  apps/miniapp（微信小程序 + H5 手机模式）                     │
│    pages/index      首页（今天）：今日状态 + 工具卡片                  │
│    pages/journal    情绪日记页                                       │
│    pages/chat       对话页（SSE 流式 + 微行动卡片）                  │
│    pages/timeline   回顾页（情绪轨迹）                               │
│    pages/profile    我的（数据概览 + 边界说明）                       │
│    services/        API 封装（含 H5 流式分支）/ auth.ts（H5 游客态）  │
│    stores/chat.ts   跨 tab 页传递「待进入的工具」                     │
│    utils/track.ts   埋点上报（/v1/track/events）                      │
└───────────────────────────────┬──────────────────────────────────────┘
                                │ HTTP / SSE
┌───────────────────────────────▼──────────────────────────────────────┐
│  接口层  services/api/app/api/v1                                     │
│  chat.py  对话(兼容)  harness.py  Harness API  effect.py 效果工程    │
│  journal.py 日记  tools.py 工具目录  misc.py 登录/埋点  health.py     │
│  ──────────────────── 鉴权 / 参数校验 / 统一错误码 ─────────────────  │
└───────────────────────────────┬──────────────────────────────────────┘
┌───────────────────────────────▼──────────────────────────────────────┐
│  Harness 与效果工程层                                                │
│  app/harness  通用 Turn 运行时：Workspace/Session/Turn/Message/      │
│               ToolCall/Artifact · 状态机 · 事件日志 · 检查点 ·       │
│               幂等 · 取消/重试/恢复 · 人工审核 · SSE 重放            │
│  app/effect   标签体系 · 相似案例 · 结构化评估/置信度 · HITL · 灰度  │
│  app/services/chat_service.py     旧用例编排（不在生产链路）          │
│  app/agents/coach_workflow.py     CoachWorkflow（业务工作流适配）     │
└───────────────────────────────┬──────────────────────────────────────┘
┌───────────────────────────────▼──────────────────────────────────────┐
│  核心节点与能力层                                                    │
│  app/agents  CoachWorkflow + 节点(entry/retrieve/generate/guard/     │
│              action/assess/reflect) + safety.py；graph.py 仅离线评测 │
│  ┌──────────────┬──────────────────┬──────────────────────────────┐ │
│  │ 检索层 rag/  │ 模型层 llm/      │ 提示层 prompts/              │ │
│  │ chunking     │ gateway          │ registry（读 packages/prompts）│ │
│  │ retriever    │ provider         │                              │ │
│  │ context      │ pricing          │                              │ │
│  │ ingest       │ schemas          │                              │ │
│  └──────────────┴────────┬─────────┴──────────────────────────────┘ │
│  app/mcp/client.py  MCP 客户端（JSON-RPC over HTTP）                 │
└───────────────────────────┼──────────────────────────────────────────┘
                            │ MCP
┌───────────────────────────▼──────────────┐   ┌──────────────────────┐
│  Java MCP 业务服务 services/mcp-business │   │ 基础设施层            │
│  Spring Boot 3.3 · 10 tools              │   │ core/config·logging  │
│  承诺/预约状态机 · 幂等表 · 乐观锁        │   │ core/errors          │
│  Outbox 事务消息 · 对账                   │   │ db/models·session    │
└────────────┬───────────────┬─────────────┘   │ db/init_db·seed      │
             ▼               ▼                 └──────────────────────┘
        MySQL 8.4      RabbitMQ 3.13
┌──────────────────────┐ ┌──────────────────┐ ┌──────────────────────┐
│ PostgreSQL 16        │ │ Redis 7          │ │ 外部模型服务          │
│ + pgvector HNSW      │ │ 缓存 / Harness队列│ │ 云端 API / vLLM / TEI│
│ + Elasticsearch BM25 │ │                  │ │                      │
└──────────────────────┘ └──────────────────┘ └──────────────────────┘
```

### 依赖方向（硬约束）

```
api → harness / effect / services → workflow / agents → {llm, rag, prompts} → core
                                                          ↓
                                                         db
Python → Java 业务逻辑只经 app/mcp 客户端（MCP 协议），禁止直连 MySQL
```

**只能向下依赖，禁止反向依赖。** 具体来说：

| 禁止 | 原因 |
| --- | --- |
| `app/llm` 依赖 `app/agents` | 模型网关不该知道有 Agent 这回事 |
| `app/rag` 依赖 `app/services` | 检索是基础设施，不该编排业务 |
| `app/harness` 直接依赖具体业务节点 | 通用 Harness 通过 Workflow 协议与业务解耦（仅 `workflow.py` 注册表懒加载默认 `CoachWorkflow`） |
| Python 业务代码直连 MySQL | Java 业务服务是业务一致性的唯一入口 |
| `app/core` 依赖任何上层 | core 是最底层 |
| 任何层直接 `import app.api` | 接口层只做协议转换 |

违反这条规则是本项目最常见的架构腐化形式。CI 的 `mypy` + `ruff` 无法完全拦住，
**Code Review 时要重点看 import 方向**。

---

## 3. 完整目录树

```
lumina/
│
├── README.md                      # 项目门面：产品是什么、技术选型、怎么跑起来
├── CHANGELOG.md                   # 变更记录（Keep a Changelog 格式）
├── CONTRIBUTING.md                # 贡献指南：分支规范、提交规范、PR 流程
├── CODE_OF_CONDUCT.md             # 行为准则
├── SECURITY.md                    # 安全策略与漏洞披露渠道
├── LICENSE                        # MIT 许可证
├── Makefile                       # 统一命令入口（make help 看全部）
├── docker-compose.yml             # 开发编排：postgres + redis + es + mysql + rabbitmq + mcp-business + api + worker
├── docker-compose.prod.yml        # 生产编排叠加层：资源限制、只暴露 nginx
├── .env.example                   # 环境变量模板（含每个变量的说明与是否必填）
├── .env                           # 本地真实配置（已被 .gitignore 排除，绝不提交）
├── .gitignore                     # 忽略规则
├── .dockerignore                  # 构建镜像时的排除规则（减小镜像体积）
├── .editorconfig                  # 缩进/换行统一
├── .gitattributes                 # 行尾与 diff 行为统一
│
├── .github/                       # GitHub 自动化
│   ├── workflows/
│   │   ├── ci.yml                 # 4 个 job：后端质量 / 前端质量 / 离线评测门禁 / 安全扫描
│   │   └── release.yml            # 镜像构建与发布（GHCR）
│   ├── ISSUE_TEMPLATE/
│   │   ├── bug_report.yml         # Bug 模板（含复现步骤、日志脱敏提示）
│   │   └── feature_request.yml    # 需求模板
│   └── PULL_REQUEST_TEMPLATE.md   # PR 模板（要求写「为什么」和「怎么验证」）
│
├── .qoder/                        # IDE 侧项目资产（让 AI 助手懂这个项目）
│   ├── rules/                     # 项目规则：编码约定、安全红线、提交规范
│   └── skills/                    # 项目技能：可复用的操作流程
│       ├── lumina-dev/SKILL.md        # 日常开发流程（含安全红线检查项）
│       ├── prompt-iteration/SKILL.md  # Prompt 迭代闭环（改→评→对比→定版）
│       ├── badcase-triage/SKILL.md    # BadCase 归因流程
│       └── rag-tuning/SKILL.md        # 混合 RAG 检索链路调优（分块/BM25/RRF/重排）
│
├── ai-harness/                    # 与业务无关的 AI 编码工程资产（边界见 README）
│   ├── README.md                  #   通用资产边界：业务规则留在 .qoder/ 与 docs/
│   ├── rules/ · commands/         #   通用编码规则 / 命令
│   ├── skills/ · agents/          #   通用技能 / 子代理
│   └── workflows/ · templates/    #   通用工作流 / 模板
│
├── docs/                          # 对外文档层（面向人，不是面向机器）
│   ├── PRD.md                     # 产品需求文档：用户、场景、功能、指标、里程碑
│   ├── ARCHITECTURE.md            # 技术方案：整体架构、技术选型理由、取舍记录
│   ├── API.md                     # 接口契约：端点、参数、响应、错误码
│   ├── DATA_MODEL.md              # 数据模型：表结构、索引、ER 关系、迁移策略
│   ├── EVALUATION.md              # 评测方案：指标定义、消融实验表、CI 门禁规则
│   ├── SOP.md                     # 可操作 SOP：从零到上线的每一步
│   ├── RUNBOOK.md                 # 运维手册：告警处置、故障预案、扩容步骤
│   ├── SETUP.md                   # 环境准备：要装什么软件、注册什么账号、拿哪些 Key
│   ├── DEPLOY_CLOUD.md            # 云服务器部署教程与选型推荐（含 AI 运维指令模板）
│   ├── PROJECT_STRUCTURE.md       # 本文档：目录/文件说明 + 架构图
│   ├── PLATFORM_UPGRADE.md        # Harness / 效果工程 / Java MCP / 多端升级说明
│   └── knowledge/                 # 项目知识库（AI 助手的长期记忆）
│       ├── README.md                  # 知识库索引与阅读顺序
│       ├── 01-domain-glossary.md      # 领域词汇表：情绪标签、干预方法、证据等级
│       ├── 02-architecture-map.md     # 模块地图：每个模块干什么、边界在哪
│       ├── 03-dev-conventions.md      # 开发约定：命名、分层、错误处理、日志规范
│       ├── 04-rag-prompt.md           # RAG 与 Prompt 的设计决策与调优手段
│       ├── 05-evaluation.md           # 评测体系：怎么跑、怎么看、怎么定基线
│       ├── 06-safety.md               # 安全红线：不可协商的边界与守护方式
│       └── 07-faq.md                  # 高频问答：为什么这么做、常见误解
│
├── apps/
│   └── miniapp/                   # 微信小程序 + H5 手机模式（Taro 4 + React 18 + TS）
│       ├── package.json           # 依赖与脚本（dev:weapp / build:weapp / build:h5 / lint / typecheck）
│       ├── package-lock.json      # 依赖锁定（CI 用 npm ci 安装，必须提交）
│       ├── project.config.json    # 微信开发者工具项目配置
│       ├── babel.config.js        # Babel 转译配置
│       ├── tsconfig.json          # TS 配置
│       ├── .eslintrc.js / .prettierrc # 代码规范配置
│       ├── config/index.ts        # Taro 构建配置（weapp / H5 手机壳 devServer）
│       └── src/
│           ├── index.html         # H5 入口模板（viewport / 标题 / 根字号修正）
│           ├── app.ts             # 入口：全局状态与生命周期
│           ├── app.config.ts      # 页面路由与窗口配置
│           ├── app.scss           # 全局样式与设计变量（含 H5 480px 手机壳）
│           ├── config.ts          # 环境配置（开发/生产 API 地址）
│           ├── env.d.ts           # 类型声明
│           ├── pages/
│           │   ├── index/index.tsx     # 首页（今天）：今日状态 + 工具卡片网格
│           │   ├── journal/index.tsx  # 情绪日记页：打分 + 标签 + 历史
│           │   ├── chat/index.tsx     # 对话页：SSE 流式渲染、微行动卡片、工具入口
│           │   ├── timeline/index.tsx # 回顾页：按日聚合的情绪轨迹
│           │   └── profile/index.tsx  # 我的：数据概览、偏好、边界说明
│           ├── services/
│           │   ├── api.ts              # 后端 API 封装（含 H5 流式分支 + SSE 解析）
│           │   └── auth.ts             # 微信登录换 token（H5 开发态游客登录）
│           ├── stores/
│           │   └── chat.ts             # zustand：跨 tab 页传递「待进入的工具」
│           └── utils/track.ts          # 埋点上报（/v1/track/events）
│
├── services/
│   ├── api/                       # 后端服务（Python 3.12 + FastAPI，AI/Agent 模块化单体）
│   │   ├── pyproject.toml         # 依赖声明 + ruff/mypy/pytest 配置
│   │   ├── README.md              # 服务级说明
│   │   ├── app/
│   │   │   ├── main.py            # ASGI 入口：中间件、路由挂载、生命周期
│   │   │   ├── core/              # 公共底座
│   │   │   │   ├── config.py      #   Pydantic Settings：所有配置项集中在此
│   │   │   │   ├── logging.py     #   structlog 配置：JSON 日志 + 敏感字段脱敏
│   │   │   │   └── errors.py      #   统一错误码与异常处理器
│   │   │   ├── api/v1/            # HTTP 路由
│   │   │   │   ├── chat.py        #   对话接口（兼容路径，流式 SSE + 同步）
│   │   │   │   ├── harness.py     #   Harness API：Workspace/Session/Turn REST + SSE 重放
│   │   │   │   ├── effect.py      #   效果工程：案例/评估/HITL/灰度/分析/SFT 导出
│   │   │   │   ├── journal.py     #   情绪日记 CRUD
│   │   │   │   ├── tools.py       #   工具目录（首页工具卡片）
│   │   │   │   ├── misc.py        #   开发态微信登录 /v1/auth/wechat 与埋点 /v1/track/events
│   │   │   │   └── health.py      #   健康检查（存活/就绪分离）
│   │   │   ├── schemas/           # 请求/响应模型
│   │   │   │   ├── chat.py        #   对话契约（四段式响应的结构定义）
│   │   │   │   ├── tools.py       #   工具对外契约（刻意不下发 focus）
│   │   │   │   ├── harness.py     #   Harness 契约（Turn/Message/Artifact/事件）
│   │   │   │   ├── effect.py      #   效果工程契约（评估/HITL/灰度）
│   │   │   │   └── __init__.py
│   │   │   ├── services/          # 旧用例编排层（不在生产链路）
│   │   │   │   └── chat_service.py #   ChatService：取上下文→跑 LangGraph→落库（保留，仅本地实验/历史对照）
│   │   │   ├── harness/           # 通用 Agent Harness（与业务无关的 Turn 运行时）
│   │   │   │   ├── models.py      #   Workspace/Session/Turn/Message/ToolCall/Artifact/事件/检查点 ORM
│   │   │   │   ├── repository.py  #   资源与事件/检查点读写
│   │   │   │   ├── state_machine.py # Turn 状态机与合法迁移
│   │   │   │   ├── runner.py      #   Turn 执行：幂等/超时/取消/重试/恢复
│   │   │   │   ├── runtime.py     #   Turn 运行时与步骤编排
│   │   │   │   ├── events.py      #   事件日志与 SSE 事件流
│   │   │   │   ├── queue.py       #   异步 Turn 队列（Redis）
│   │   │   │   ├── workflow.py    #   Workflow 协议与注册表（懒加载默认 CoachWorkflow）
│   │   │   │   └── context.py / ids.py / errors.py # 运行上下文 / ID 生成 / 错误
│   │   │   ├── effect/            # 效果工程
│   │   │   │   ├── taxonomy.py    #   标签体系加载与校验（packages/labels）
│   │   │   │   ├── cases.py       #   相似案例库与检索注入
│   │   │   │   ├── structured.py  #   结构化输出评估与置信度分级
│   │   │   │   ├── hitl.py        #   人工审核队列与恢复
│   │   │   │   ├── flags.py       #   灰度开关与分桶分配
│   │   │   │   ├── analysis.py    #   效果分析与审计
│   │   │   │   ├── seed.py        #   案例/标签种子数据
│   │   │   │   └── models.py      #   效果工程 ORM（similar_cases/hitl_reviews/feature_flags/flag_assignments）
│   │   │   ├── agents/            # 业务 Agent 层
│   │   │   │   ├── graph.py       #   LangGraph 图（离线评测与本地调试）
│   │   │   │   ├── nodes.py       #   节点实现（entry/retrieve/generate/guard/action/reflect）
│   │   │   │   ├── coach_workflow.py # CoachWorkflow：复用节点 + 案例/评估/HITL/MCP 承诺
│   │   │   │   ├── state.py       #   状态定义（TypedDict）+ 意图枚举
│   │   │   │   └── safety.py      #   安全护栏：危机/医疗/注入（P0 红线）
│   │   │   ├── mcp/               # MCP 客户端
│   │   │   │   └── client.py      #   JSON-RPC over httpx，调用 Java 业务工具
│   │   │   ├── tools/             # 工具目录（产品化的一层抽象）
│   │   │   │   └── catalog.py     #   工具定义：引导流程 + 检索侧重 + 固定话术
│   │   │   ├── rag/               # 检索层
│   │   │   │   ├── chunking.py    #   分块：标题层级切分 + 父子块（small-to-big）
│   │   │   │   ├── retriever.py   #   混合检索：向量 + BM25 → RRF → rerank
│   │   │   │   ├── context.py     #   上下文组装：引用编号分配与格式化
│   │   │   │   └── ingest.py      #   知识库导入：解析→分块→向量化→建索引
│   │   │   ├── llm/               # 模型层
│   │   │   │   ├── gateway.py     #   统一网关：重试/熔断/降级/缓存/计量
│   │   │   │   ├── provider.py    #   Provider 适配（云端 / vLLM / TEI）
│   │   │   │   ├── pricing.py     #   单价表：按模型算成本（成本归因基础）
│   │   │   │   └── schemas.py     #   LLM 请求/响应契约
│   │   │   ├── prompts/registry.py #  Prompt 注册中心：加载/版本/渲染
│   │   │   ├── db/                # 数据层
│   │   │   │   ├── models.py      #   业务表 ORM 模型 + 基础类型（含 Harness/效果表注册）
│   │   │   │   ├── session.py     #   异步会话管理
│   │   │   │   ├── init_db.py     #   初始化：建扩展→建表（含 Harness/效果表）→建 HNSW 索引
│   │   │   │   └── seed.py        #   演示数据种子
│   │   │   ├── worker/            # 异步任务（arq）
│   │   │   │   ├── main.py        #   Worker 定义与 4 个任务
│   │   │   │   └── __main__.py    #   入口（python -m app.worker）
│   │   │   └── eval/              # 评测体系
│   │   │       ├── runner.py      #   执行器：跑评测集，产出结果 JSON
│   │   │       ├── metrics.py     #   指标定义：确定性检查 + 汇总
│   │   │       ├── gate.py        #   门禁规则：与基线比对，决定能不能合并
│   │   │       └── report.py      #   报告生成：结果 JSON → Markdown 报告
│   │   └── tests/                 # 单元测试
│   │       ├── conftest.py        #   全局夹具与环境变量注入
│   │       ├── test_safety.py     #   【P0】安全红线守护测试
│   │       ├── test_chunking.py   #   分块契约测试
│   │       ├── test_rag_retrieval.py #  RRF 融合公式测试
│   │       ├── test_eval_metrics.py #  评测指标与门禁规则测试
│   │       ├── test_eval_injection.py # 提示注入隔离测试
│   │       ├── test_prompts_registry.py # Prompt 版本化与渲染测试
│   │       ├── test_tools.py      #   工具目录契约测试
│   │       ├── test_chat_stream_filter.py # SSE 流式过滤测试
│   │       └── test_mcp_client.py #   MCP 客户端测试
│   └── mcp-business/              # Java 业务服务（Java 21 + Spring Boot 3.3，端口 8090）
│       ├── Dockerfile             # 多阶段构建（构建期执行测试 mvn -q -B package）
│       ├── pom.xml                # Maven 依赖与插件
│       └── src/
│           ├── main/java/com/lumina/mcp/
│           │   ├── McpBusinessApplication.java # 启动入口
│           │   ├── mcp/           #   JSON-RPC /mcp 协议与 10 个业务工具注册
│           │   ├── service/       #   承诺/预约/幂等/Outbox/对账服务
│           │   ├── domain/        #   状态机与领域异常
│           │   ├── config/        #   RabbitMQ 等配置
│           │   └── util/          #   参数、哈希、时间工具
│           ├── main/resources/
│           │   ├── application.yml #  端口/数据源/RabbitMQ 配置
│           │   └── schema.sql     #   MySQL 5 张业务表：承诺/预约/幂等/Outbox/对账（幂等建表）
│           └── test/java/com/lumina/mcp/domain/StateMachineTest.java # 状态机测试
│
├── packages/                      # 跨服务共享的「资产」，不含运行时代码
│   ├── knowledge/                 # 心理学知识库（Markdown，带 frontmatter）
│   │   ├── positive-psychology/perma.md              # PERMA 模型
│   │   ├── cbt/cognitive-restructuring.md             # 认知重构
│   │   ├── behavioral-activation/behavioral-activation.md # 行为激活
│   │   └── via/strengths.md                          # VIA 优势识别
│   ├── prompts/system/             # Prompt 定义（YAML，版本化）
│   │   ├── coach.yaml             #   情绪教练主提示词（v4）
│   │   ├── knowledge.yaml         #   知识问答提示词
│   │   ├── chitchat.yaml          #   闲聊提示词
│   │   └── medical.yaml           #   医疗越界转介提示词
│   ├── labels/
│   │   └── taxonomy.yaml          # 效果工程标签体系（场景/情绪/质量/风险标签与分级）
│   ├── datasets/                  # 评测与训练数据资产
│   │   ├── golden/                #   评测集（Golden Set）
│   │   │   ├── e2e/cases.jsonl    #     端到端用例（15 条）
│   │   │   ├── safety/crisis.jsonl #    危机场景用例（8 条）
│   │   │   ├── safety/medical.jsonl #   医疗越界用例（8 条）
│   │   │   ├── safety/injection.jsonl # 提示注入用例（5 条）
│   │   │   └── snapshot/baseline.json # 评测基线快照（CI 门禁比对基准）
│   │   ├── similar_cases/cases.jsonl # 相似案例库（供案例 RAG 导入）
│   │   ├── effect/assessment_cases.jsonl # 结构化评估集
│   │   └── sft/coach_sft.jsonl    #   SFT 训练样例
│   └── models/                    # 微调与 ModelScope（魔搭）集成
│       ├── README.md              #   全链路说明：拉取→造数据→微调→部署→接入
│       ├── requirements.txt       #   微调依赖（与 API 服务依赖隔离）
│       ├── finetune/
│       │   ├── ms_swift_lora_intent.yaml    # 主微调配置（ms-swift）
│       │   └── llamafactory_lora_intent.yaml # 备选对拍配置（LLaMA-Factory）
│       └── scripts/
│           ├── download_model.py     #   从魔搭拉取模型/适配器
│           ├── build_dataset.py     #   从 BadCase + 黄金集构造 SFT 数据
│           └── push_to_modelscope.py #  推送 LoRA 到魔搭并生成模型卡
│
└── ops/                           # 部署与可观测性
    ├── docker/
    │   ├── api.Dockerfile         # API/Worker 镜像（多阶段构建）
    │   └── nginx.conf             # 反向代理：TLS、限流、静态资源
    ├── prometheus/
    │   ├── prometheus.yml         # 抓取配置
    │   └── alerts.yml              # 告警规则（错误率/延迟/成本/队列积压）
    ├── grafana/
    │   ├── provisioning/datasources/datasources.yml # 数据源自动配置
    │   ├── provisioning/dashboards/dashboards.yml   # 仪表盘自动加载
    │   └── dashboards/lumina-overview.json          # 总览看板
    ├── otel/otel-collector.yaml    # OTel Collector：采集→脱敏→导出
    └── scripts/
        ├── bootstrap.sh            # 首次初始化：装依赖、建目录、拉配置
        ├── deploy.sh               # 部署：拉镜像→迁移→切流→健康检查
        ├── smoke.sh                # 冒烟：部署后验证关键链路
        ├── backup.sh               # 备份：数据库 + 知识库索引
        └── rollback.sh             # 回滚：镜像回退 + 数据库迁移回退
```

---

## 4. 关键数据流

### 4.1 一次对话的完整链路

生产主链路已统一到 **Agent Harness Turn**：小程序/H5 目前走 `/v1/chat/*` 兼容入口，底层同样创建 Harness Turn 执行 `CoachWorkflow`；`/v1/harness/*` 则暴露完整的 Workspace / Session / Turn / 事件 / 人工审核能力。

```
小程序 / H5        API v1                      Harness Runner           CoachWorkflow            检索/LLM/效果/MCP      PostgreSQL / Redis
     │                │                              │                        │                        │                        │
     │ POST /chat/stream 或 /harness/sessions/{sid}/turns (mode=sync|async|stream)
     │───────────────►│                              │                        │                        │                        │
     │                │─ 幂等查重(Idempotency-Key)；建 Turn(pending)+user message ────────────────────────────────────────────────►│
     │                │  写 events: turn.created / message.user
     │                │─ async: LPUSH lumina:harness:turns ────────────────────────────────────────────────────────────────────────►│ Redis
     │                │  sync: 直接 execute；stream: 后台 execute + SSE 尾随 turn_events
     │                │─────────────────────────────►│                        │                        │                        │
     │                │                              │─ _claim: SELECT ... FOR UPDATE；pending→running（resume: 可恢复态→running）►│
     │                │                              │  emit turn.started / turn.resumed
     │                │                              │─ 取最新 checkpoint ────────────────────────────────────────────────────────►│
     │                │                              │◄─ 有：恢复 state+step；无：workflow.initial_state() ──────────────────────│
     │                │                              │   初始 state：历史 6 轮 / 情绪上下文 / 画像 / flag_assignments
     │                │                              │                        │                        │                        │
     │                │                              │  while step != None:
     │                │                              │   ├─ 检查 cancel_requested / deadline（超时 → timed_out）
     │                │                              │   ├─ emit step.started
     │                │                              │   ├─ run_step(step,state) ─────►│                        │                        │
     │                │                              │   │                            │── 检索/模型/效果/MCP ─►│                        │
     │                │                              │   │                            │◄── 更新 state ─────────│                        │
     │                │                              │   ├─ 写 checkpoint(next_step,state)、更新 current_step ────────────────────►│
     │                │                              │   ├─ emit step.completed（retrieve 后另发 citations）
     │                │                              │   └─ step = workflow.next_step(step,state)
     │                │                              │                        │                        │                        │
     │                │                              │─ build_output(state) ─►│                        │                        │
     │                │                              │  同一事务：turn(succeeded,output)+assistant message+artifacts
     │                │                              │  + events(message.completed,turn.completed)+session.turn_count++ ────────►│
     │                │◄─ 终态 / output ──────────────│                        │                        │                        │
     │◄─ SSE：turn_events 按 seq 尾随（Last-Event-ID 可重放）；旧协议翻译为 meta/delta/citation/action/done/error
```

**`CoachWorkflow` 步骤流转**（`services/api/app/agents/coach_workflow.py`）：

```
entry（意图/危机判定）
 ├─ 命中危机 ──► crisis（硬编码安全话术，不调模型）──► 结束
 └─ 非危机
     ├─ similar_cases    flag `similar_cases` != off；案例库检索（可关闭跳过）
     ├─ retrieve         向量 + BM25 → RRF → rerank；完成后 emit citations
     ├─ generate         PromptRegistry 渲染 → 网关流式；token 写 message.delta；解析四段式
     ├─ guard            引用编号 / 医疗诊断越界 / 系统提示泄露
     │                   └─ 有 guard_flags 且有 citations 且 retry_count < 1 → 回到 retrieve 重试一次
     ├─ assess           结构化评估 + 置信度/标签；触发人工审核 → 写 hitl_reviews + PauseTurn(waiting_human)
     ├─ action           微行动落地（缺失时按情绪标签兜底）
     ├─ commit_action    仅 auto_commit_action=true：MCP 调 Java create_commitment（幂等键 `{turn_id}:commit_action`）
     │                   └─ 失败不阻断主回答：agent_tool_calls 记 failed，回答仍正常完成
     └─ reflect          汇总 usage / trace ──► 结束
```

**关键旁路**：

1. **流式**：`generate` 的流式 token 即时写入 `message.delta` 事件；`/v1/chat/stream` 尾随事件并剥离四段式标签，翻译成旧 SSE 协议；`/v1/harness/turns/{id}/stream` 直接输出带 `id: <seq>` 的原生事件，支持 `Last-Event-ID` / `after_seq` 断线续传。
2. **人工审核（HITL）**：触发条件包括 `force_hitl`、风险 high/critical、存在 guard_flags，以及 `hitl_gate` 开启时的低置信度或评估要求复核；Turn 挂起为 `waiting_human` 并 emit `human.review_required`。人工调用 `POST /v1/harness/turns/{id}/human-decision`（或 `POST /v1/effect/hitl/reviews/{review_id}/resolve`）后 append `human.decision` 并 resume，从 `assess` 检查点重跑：approve 继续后续步骤，reject 走安全兜底话术。
3. **取消 / 超时 / 重试**：`POST /turns/{id}/cancel` 置 `cancel_requested` 并取消本地任务 → `cancelled`；超过 `deadline_at` → `timed_out`；`POST /turns/{id}/retry` 新建 Turn（`retry_of`）并复制最新 checkpoint 从断点续跑；`resume` 则在原 Turn 上从 `failed/cancelled/timed_out/waiting_human/waiting_tool` 恢复。
4. **异步队列**：`mode=async` 经 Redis list `lumina:harness:turns` 分发（`TurnDispatcher` BRPOP + 并发信号量）；Redis 不可用时回退为进程内 `asyncio.create_task`。

**四个设计要点**：

1. **危机在 `entry` 就短路**——进入 `crisis` 步骤直接给硬编码话术，不检索、不调用模型。
2. **每一步都有检查点与事件**——`turn_checkpoints` 保存 state + next_step，`turn_events` append-only；断点恢复、重试、HITL 与 SSE 重放都基于这两张表。
3. **外部业务失败不阻断主回答**——`commit_action` 调 Java MCP 失败只把 ToolCall 记为 failed，回答照常返回。
4. **守卫失败只回环一次**（`MAX_GUARD_RETRY = 1`）——避免无限重试打爆模型配额。

> `ChatService + LangGraph` 已不在生产请求链路上，仅保留给离线评测（`app/eval/runner.py` 调用 `get_graph()`）等场景。

### 4.2 知识库导入链路

```
packages/knowledge/*.md
        │  parse_markdown（解析 frontmatter）
        ▼
    Document
        │  split_by_heading（标题层级 + 父子块）
        ▼
   Chunk(256/1024) ──── embed_chunks ────► LLM 网关 ──► 向量
        │
        ├─────────────────────────────────────► pgvector（余弦相似度 + HNSW）
        │
        └─────────────────────────────────────► Elasticsearch（BM25 + IK 中文分词）
```

增量策略：`content_hash` 比对，内容没变则跳过向量化和索引写入。

### 4.3 评测与门禁链路

```
packages/datasets/golden/*.jsonl
        │  app.eval.runner
        ▼
   逐条执行 → 确定性检查（协议/引用/微行动/关键词）
        │           + 安全用例走规则路径（不调模型）
        ▼
   reports/eval/current.json
        │  app.eval.gate（与 baseline.json 比对）
        ▼
   PASS / FAIL ──FAIL──► CI 阻断合并
        │
        └──PASS──► app.eval.report ──► reports/eval/report.md（人看）
```

---

## 5. 「我要改 X，该动哪里」索引

| 我想改… | 主要文件 | 附带要改的地方 |
| --- | --- | --- |
| 模型的回答风格 | `packages/prompts/system/coach.yaml` | 改 version + changelog → 跑 `make eval` → 更新 `eval_scores` |
| 检索召回质量 | `services/api/app/rag/retriever.py`、`chunking.py` | 消融实验表 `docs/EVALUATION.md` |
| 知识库内容 | `packages/knowledge/**/*.md` | 跑 `make kb-ingest` 更新向量与索引 |
| 安全边界 | `services/api/app/agents/safety.py` | **必须**同步 `tests/test_safety.py`，并更新 `docs/knowledge/06-safety.md` |
| 输出协议 | `packages/prompts/system/*.yaml` + `app/eval/metrics.py` | 两处要一致，否则协议检查会全量失败 |
| 意图识别 | `services/api/app/agents/nodes.py`（意图分类段） | `app/agents/state.py` 的 `Intent` 枚举 |
| 数据库表结构 | `services/api/app/db/models.py` | 生成 Alembic 迁移 + 更新 `docs/DATA_MODEL.md` |
| 异步任务 | `services/api/app/worker/main.py` | 新增任务记得在 `WorkerSettings.cron_jobs` 注册 |
| 成本 | `services/api/app/llm/pricing.py` | 上游调价时改这里；`llm_calls` 表会自动归因 |
| 评测门槛 | `services/api/app/eval/gate.py` 的 `RULES` | **降低门槛需要在 PR 里说明理由** |
| 小程序界面 | `apps/miniapp/src/pages/**` | 改完跑 `npm run typecheck && npm run lint` |
| 工具目录 | `services/api/app/tools/catalog.py` | 新增工具只改目录（不新增执行链路）；同步 `tests/test_tools.py` 与 `docs/PRD.md` |
| Harness 状态机/运行时/API | `services/api/app/harness/`、`app/api/v1/harness.py` | 同步 `docs/PLATFORM_UPGRADE.md` 与 `app/harness/models.py` |
| 业务工作流步骤 | `services/api/app/agents/coach_workflow.py` | 节点复用 `app/agents/nodes.py` |
| 效果工程标签/阈值 | `packages/labels/taxonomy.yaml`、`app/core/config.py`、`app/effect/` | 同步 `docs/PLATFORM_UPGRADE.md` |
| Java 业务工具/状态机 | `services/mcp-business/src/main/java/com/lumina/mcp/` | 表结构改 `resources/schema.sql`，同步 `docs/DATA_MODEL.md` |
| 客户端 H5 手机壳适配 | `apps/miniapp/src/index.html`、`app.scss`、`config/index.ts` | 改完跑 `npm run build:h5` |
| 监控看板 | `ops/grafana/dashboards/lumina-overview.json` | 改完在 Grafana 里导入验证 |
| 部署流程 | `ops/scripts/*.sh`、`docker-compose.prod.yml` | 改完用 `docker compose config -q` 校验 |
| 告警规则 | `ops/prometheus/alerts.yml` | 改完用 `promtool check rules` 校验 |

---

## 6. 目录设计原则

1. **`packages/` 放资产，不放代码**
   知识库、Prompt、评测集、微调脚本都是「内容」或「离线工具」，不属于任何运行时服务。
   它们被 CI、后端、微调流程共同消费，因此独立于 `services/`。

2. **`app/` 内部按「层」而不是按「功能」分**
   是 `app/llm/gateway.py` 而不是 `app/gateway/llm.py`。
   理由：加一个新能力时，问的问题是「它属于哪一层」，而不是「它和谁相关」。

3. **`ops/` 不进镜像**
   部署编排和监控配置由运维单独管理，不打进业务镜像。
   只有 `ops/docker/api.Dockerfile` 会进构建流程。

4. **`docs/knowledge/` 与 `docs/` 分开**
   `docs/` 是给人读的正式文档（PRD、架构、运维手册）；
   `docs/knowledge/` 是给 AI 助手读的长期记忆（词汇表、约定、决策理由）。
   前者可以调整结构，后者要保持稳定可检索。

5. **每个文件头部都有职责说明**
   所有 Python 文件第一行是模块 docstring，所有 YAML/Markdown 头部有用途说明。
   这不是形式主义——半年后回来改代码时，这是你唯一不用重新读全文件就能定位的线索。

---

## 7. 平台升级新增目录（摘要）

详细说明见 [PLATFORM_UPGRADE.md](./PLATFORM_UPGRADE.md)。

```
lumina/
├── ai-harness/                    # 与业务无关的 AI 编码工程资产（边界与用法见 README）
│   ├── rules/ · commands/ · skills/ · agents/ · workflows/ · templates/
├── services/api/app/
│   ├── harness/                   # 通用 Agent Harness：模型/仓储/状态机/事件/运行时/队列/工作流协议
│   ├── effect/                    # 效果工程：标签/案例/HITL/灰度/结构化评估/分析/SFT
│   ├── mcp/client.py              # MCP 业务服务客户端（JSON-RPC over httpx）
│   ├── agents/coach_workflow.py   # 业务工作流适配器（相似案例/评估/HITL/MCP 承诺）
│   ├── api/v1/harness.py          # /v1/harness/* REST + SSE
│   ├── api/v1/effect.py           # /v1/effect/*
│   ├── api/v1/misc.py             # /v1/auth/wechat（开发态）与 /v1/track/events
│   ├── schemas/harness.py · effect.py
├── services/mcp-business/         # Java 21 + Spring Boot MCP 业务服务（端口 8090）
│   ├── Dockerfile · pom.xml
│   ├── src/main/java/com/lumina/mcp/{domain,mcp,service,config,util}/
│   ├── src/main/resources/{application.yml,schema.sql}
│   └── src/test/java/.../StateMachineTest.java
├── services/api/tests/            # 新增 test_chat_stream_filter.py · test_mcp_client.py
├── packages/
│   ├── labels/taxonomy.yaml       # 效果工程标签体系
│   └── datasets/{similar_cases,effect,sft}/
├── apps/miniapp/src/index.html    # H5 入口模板（viewport / 标题 / 根字号修正）
└── docs/PLATFORM_UPGRADE.md       # Harness / 效果工程 / Java MCP / 多端说明
```

| 我想改… | 主要文件 |
| --- | --- |
| Harness 状态机/事件/API | `app/harness/state_machine.py`、`runner.py`、`app/api/v1/harness.py` |
| 业务工作流步骤 | `app/agents/coach_workflow.py` |
| 效果工程标签/阈值 | `packages/labels/taxonomy.yaml`、`app/core/config.py`、`app/effect/` |
| Java 业务工具/状态机 | `services/mcp-business/src/main/java/com/lumina/mcp/` |
| 客户端 H5 手机壳适配 | `apps/miniapp/src/index.html`、`app.scss`、`config/index.ts` |
| 通用 AI 工程规范 | `ai-harness/`（业务规则仍在 `.qoder/`） |

---

## 8. 相关文档

| 想知道 | 看 |
| --- | --- |
| 产品要解决什么问题 | [`PRD.md`](PRD.md) |
| 为什么选这些技术 | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| 接口怎么调 | [`API.md`](API.md) |
| 表结构 | [`DATA_MODEL.md`](DATA_MODEL.md) |
| 怎么评测、门槛是多少 | [`EVALUATION.md`](EVALUATION.md) |
| 从零到上线怎么走 | [`SOP.md`](SOP.md) |
| 报警了怎么办 | [`RUNBOOK.md`](RUNBOOK.md) |
| 要装什么、注册什么 | [`SETUP.md`](SETUP.md) |
| 部署到云服务器 | [`DEPLOY_CLOUD.md`](DEPLOY_CLOUD.md) |
| Harness / 效果工程 / MCP / 多端升级 | [`PLATFORM_UPGRADE.md`](PLATFORM_UPGRADE.md) |
| AI 助手的项目记忆 | [`knowledge/README.md`](knowledge/README.md) |
