# Lumina · 数据模型

- 主库：PostgreSQL 16 + pgvector 0.7（业务数据 / Harness 运行态 / 效果工程）
- 业务库：MySQL 8.4 · `lumina_business`（Java MCP 业务服务独占；Python 只经 MCP 访问，不直连）
- 消息：RabbitMQ 3.13（Outbox 业务事件 `lumina.business.events` 与审计队列 `lumina.business.audit`）

字符集：UTF-8 / zh_CN；时区：Asia/Shanghai（存储 UTC，展示本地）

---

## 1. 实体关系

```
users（用户）1──n journal_entries（情绪打卡）
  │        │
  │        └──(派生) journal_insights（每日洞察）
  │
  ├──n chat_sessions（对话会话）1──n chat_messages（对话消息）        -- 旧编排表（保留历史数据）
  │                      │
  │                      └──n chat_feedback（消息反馈）1──1 bad_cases（BadCase 记录）
  │
  ├──n reflections（认知重构会话）
  ├──n strength_sessions（优势测评会话）1──n strength_answers（优势测评答题记录）
  ├──n user_profiles（用户画像）
  └──n llm_calls（模型调用流水）

-- 生产对话链路使用 2.8 的 Harness 表：
-- users（用户）1──n agent_workspaces（工作区）1──n agent_sessions（Agent 会话）1──n agent_turns（Turn 执行单元）
--              agent_turns 1──n agent_messages（Turn 消息）/ agent_tool_calls（工具调用）/ agent_artifacts（结构化产物）/
--              turn_events（Turn 事件日志）/ turn_checkpoints（节点状态快照）

kb_documents（知识库文档）1──n kb_chunks（知识库分块） (embedding vector(1024))
```

---

## 2. 表定义

### 2.1 `users`（用户）

```sql
-- 表：users（用户）
CREATE TABLE users (
    id              TEXT PRIMARY KEY,              -- 用户 ID，格式 u_<ulid>
    wechat_openid   TEXT UNIQUE NOT NULL,          -- 微信小程序 OpenID（唯一业务标识）
    unionid         TEXT,                          -- 微信开放平台 UnionID（跨应用统一身份）
    nickname        TEXT,                          -- 用户昵称
    avatar_url      TEXT,                          -- 头像 URL
    status          TEXT NOT NULL DEFAULT 'active',  -- 账号状态：active=正常 | deleted=已删除 | banned=已封禁
    settings        JSONB NOT NULL DEFAULT '{}',      -- 用户设置：推送时间、语言、隐私开关
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间（UTC）
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间（UTC）
    deleted_at      TIMESTAMPTZ                          -- 软删除时间（UTC），非空表示账号已注销/删除
);
CREATE INDEX idx_users_openid ON users(wechat_openid);
```

### 2.2 `journal_entries`（情绪打卡）

```sql
-- 表：journal_entries（情绪打卡）
CREATE TABLE journal_entries (
    id            TEXT PRIMARY KEY,                 -- 打卡记录 ID
    user_id       TEXT NOT NULL REFERENCES users(id), -- 所属用户 ID，关联 users.id
    emotion       TEXT NOT NULL,                    -- 情绪类型：joy=喜悦 | calm=平静 | expectation=期待 | gratitude=感激 |
                                                    -- fatigue=疲惫 | anxiety=焦虑 | sadness=悲伤 | anger=愤怒
    intensity     SMALLINT NOT NULL CHECK (intensity BETWEEN 1 AND 5), -- 情绪强度：1（最低）~ 5（最高）
    tags          TEXT[] NOT NULL DEFAULT '{}',     -- 情绪标签：work=工作 | interpersonal=人际 | body=身体 | finance=财务 | self=自我 | future=未来
    content       TEXT,                             -- 打卡正文，≤ 500 字
    occurred_at   TIMESTAMPTZ NOT NULL,             -- 情绪发生时间（UTC）
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(), -- 记录创建时间（UTC）
    source        TEXT NOT NULL DEFAULT 'manual'    -- 数据来源：manual=手动打卡 | import=历史导入 | agent=Agent 记录
);
CREATE INDEX idx_journal_user_time ON journal_entries(user_id, occurred_at DESC);
CREATE INDEX idx_journal_user_emotion ON journal_entries(user_id, emotion);
```

### 2.3 `chat_sessions` / `chat_messages`（对话会话 / 对话消息，旧编排表）

> 这两张表由旧 `ChatService` 链路使用，当前保留以兼容历史数据；生产对话已切到 2.8 的 `agent_sessions` / `agent_turns` / `agent_messages` / `turn_events` / `turn_checkpoints`。

```sql
-- 表：chat_sessions（对话会话，旧编排表）
CREATE TABLE chat_sessions (
    id              TEXT PRIMARY KEY,              -- 会话 ID
    user_id         TEXT NOT NULL REFERENCES users(id), -- 所属用户 ID，关联 users.id
    title           TEXT,                          -- 会话标题，由首条消息自动生成
    summary         TEXT,                          -- 会话结构化摘要，滚动压缩用
    summary_state   JSONB,                         -- 摘要状态：{topics=已聊主题, advice_given=已给建议, user_facts=用户事实}
    turn_count      INT NOT NULL DEFAULT 0,        -- 对话轮次数
    total_tokens    INT NOT NULL DEFAULT 0,        -- 累计消耗 token 数
    total_cost_cny  NUMERIC(10,6) NOT NULL DEFAULT 0, -- 累计调用成本（人民币元）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间（UTC）
);
CREATE INDEX idx_sessions_user ON chat_sessions(user_id, updated_at DESC);

-- 表：chat_messages（对话消息，旧编排表）
CREATE TABLE chat_messages (
    id              TEXT PRIMARY KEY,              -- 消息 ID
    session_id      TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE, -- 所属会话 ID，关联 chat_sessions.id
    user_id         TEXT NOT NULL,                 -- 所属用户 ID
    role            TEXT NOT NULL,                 -- 消息角色：user=用户 | assistant=助手 | system=系统
    content         TEXT NOT NULL,                 -- 消息正文
    sections        JSONB,                         -- 四段式回复内容：{empathy=共情, insight=洞察, evidence[]=依据, action=微行动}
    citations       JSONB,                         -- 引用列表：[{id, chunk_id, title, score, evidence_level}]
    intent          TEXT,                          -- 用户意图分类
    safety_verdict  JSONB,                         -- 安全判定结果：{is_cris=是否危机, is_medical=是否医疗, model_used=判定模型}
    prompt_version  TEXT,                          -- Prompt 版本号
    trace_id        TEXT,                          -- 链路追踪 ID
    latency_ms      INT,                           -- 响应耗时（毫秒）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now() -- 创建时间（UTC）
);
CREATE INDEX idx_messages_session ON chat_messages(session_id, created_at);
```

### 2.4 `llm_calls`（调用审计与成本归因）

```sql
-- 表：llm_calls（模型调用流水与成本归因）
CREATE TABLE llm_calls (
    id                TEXT PRIMARY KEY,            -- 调用流水 ID
    trace_id          TEXT,                        -- 链路追踪 ID
    user_id           TEXT,                        -- 关联用户 ID
    feature           TEXT NOT NULL,               -- 调用场景：chat=对话 | insight=洞察 | reflection=认知重构 | intent=意图识别 | guard=安全护栏 | summary=摘要
    provider          TEXT NOT NULL,               -- 模型供应商：dashscope=阿里百炼 | deepseek=DeepSeek | vllm=vLLM 自托管 | local=本地模型
    model             TEXT NOT NULL,               -- 模型名称
    prompt_version    TEXT,                        -- Prompt 版本号
    prompt_tokens     INT NOT NULL DEFAULT 0,      -- 输入 token 数
    completion_tokens INT NOT NULL DEFAULT 0,      -- 输出 token 数
    cached            BOOLEAN NOT NULL DEFAULT false, -- 是否命中缓存
    latency_ms        INT,                         -- 总耗时（毫秒）
    ttft_ms           INT,                         -- 首 token 延迟（毫秒）
    status            TEXT NOT NULL,               -- 调用状态：ok=成功 | error=失败 | timeout=超时 | fallback=降级
    error_code        TEXT,                        -- 错误码
    cost_cny          NUMERIC(10,8) NOT NULL DEFAULT 0, -- 本次调用成本（人民币元）
    request_meta      JSONB,                       -- 请求元信息：temperature、max_tokens、attempt 序号
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now() -- 创建时间（UTC）
);
CREATE INDEX idx_llm_calls_user_time ON llm_calls(user_id, created_at DESC);
CREATE INDEX idx_llm_calls_feature ON llm_calls(feature, created_at DESC);
CREATE INDEX idx_llm_calls_trace ON llm_calls(trace_id);
```

> 这张表是整个系统**最有价值的一张表**。成本、延迟、模型效果、Prompt 版本效果都能从它算出来。

### 2.5 `kb_documents` / `kb_chunks`（知识库文档 / 知识库分块）

```sql
-- 表：kb_documents（知识库文档）
CREATE TABLE kb_documents (
    id            TEXT PRIMARY KEY,                -- 文档 ID
    source_path   TEXT NOT NULL UNIQUE,            -- 源文件路径（唯一）
    title         TEXT NOT NULL,                   -- 文档标题
    theory        TEXT,                            -- 理论来源：CBT=认知行为疗法 | PERMA=幸福模型 | VIA=优势测评 | 行为激活 等
    tags          TEXT[] NOT NULL DEFAULT '{}',    -- 文档标签
    evidence_level SMALLINT NOT NULL CHECK (evidence_level BETWEEN 1 AND 5), -- 证据等级：1~5，5 表示最强证据
    applicable_to TEXT[] NOT NULL DEFAULT '{}',    -- 适用人群/场景
    contraindications TEXT[] NOT NULL DEFAULT '{}', -- 禁忌/不适用情形
    license       TEXT NOT NULL DEFAULT 'original', -- 内容授权协议
    content_hash  TEXT NOT NULL,                   -- 内容哈希，用于变更检测
    doc_version   INT NOT NULL DEFAULT 1,          -- 文档版本号
    ingested_at   TIMESTAMPTZ,                     -- 入库（向量化）时间（UTC）
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now() -- 创建时间（UTC）
);

-- 表：kb_chunks（知识库分块）
CREATE TABLE kb_chunks (
    id           TEXT PRIMARY KEY,                 -- 分块 ID
    doc_id       TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE, -- 所属文档 ID，关联 kb_documents.id
    parent_id    TEXT,                             -- 父块 ID（父子块：小块 -> 大块）
    chunk_index  INT NOT NULL,                     -- 分块在文档内的序号
    content      TEXT NOT NULL,                    -- 分块文本内容
    token_count  INT NOT NULL,                     -- 分块 token 数
    heading_path TEXT[],                           -- 标题层级路径，如 ["认知重构", "操作步骤"]
    metadata     JSONB NOT NULL DEFAULT '{}',      -- 扩展元数据
    embedding    vector(1024) NOT NULL,            -- 文本向量（1024 维）
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now() -- 创建时间（UTC）
);
CREATE INDEX idx_kb_chunks_embedding ON kb_chunks
    USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX idx_kb_chunks_doc ON kb_chunks(doc_id);
```

> **为什么 pgvector 索引参数这样设？**
> `m=16` 是召回率/内存的平衡点（官方默认 16），`ef_construction=64` 略高于默认 64 保持一致。查询时 `ef_search=200` 远大于默认 40——**检索场景更看重召回**（Recall@80 > 0.95 是硬要求），而 HNSW 的 `ef_search` 越大召回越高、延迟越高，可按 query 类型动态调整（rerank 路径用 200，纯缓存路径用 50）。

### 2.6 `bad_cases`（BadCase 质量闭环）

```sql
-- 表：bad_cases（BadCase 记录）
CREATE TABLE bad_cases (
    id                TEXT PRIMARY KEY,            -- BadCase ID
    user_id           TEXT,                        -- 关联用户 ID
    session_id        TEXT,                        -- 关联会话 ID
    message_id        TEXT,                        -- 关联消息 ID
    priority          TEXT NOT NULL DEFAULT 'P2',  -- 优先级：P0=最高 | P1=高 | P2=中 | P3=低
    category          TEXT,                        -- 8 类归因标签：retrieval=检索 | prompt=提示词 | model=模型 | safety=安全 | format=格式 | context=上下文 | cost=成本 | other=其他
    source            TEXT NOT NULL,               -- 来源：user_report=用户反馈 | manual=人工录入 | auto_rule=自动规则 | monitor=监控
    user_input        TEXT,                        -- 用户输入原文
    ai_output         TEXT,                        -- AI 输出原文
    auto_tags         TEXT[],                      -- 自动标签
    status            TEXT NOT NULL DEFAULT 'open',-- 处理状态：open=待处理 | processing=处理中 | fixed=已修复 | wontfix=不修复 | invalid=无效
    assignee          TEXT,                        -- 负责人
    note              TEXT,                        -- 备注
    promoted_case_id  TEXT,                        -- 提升为黄金集用例后的 ID
    fixed_by          TEXT,                        -- 修复该问题的 PR 编号
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间（UTC）
);
CREATE INDEX idx_badcases_status ON bad_cases(status, priority, created_at DESC);
CREATE INDEX idx_badcases_category ON bad_cases(category, created_at DESC);
```

### 2.7 其余表（简表）

```sql
-- 表：user_profiles（用户画像）
-- 用户画像：优势、偏好、长期主题（由 worker 从对话中抽取）
CREATE TABLE user_profiles (
    user_id        TEXT PRIMARY KEY REFERENCES users(id), -- 用户 ID，关联 users.id
    strengths      JSONB,          -- 优势列表：[{name=优势名, score=得分}]
    blind_spots    JSONB,          -- 盲点列表
    preferences    JSONB,          -- 偏好：喜欢的干预方式、忌讳的表达
    long_term_theme JSONB,         -- 长期主题：反复出现的话题
    memory_summary TEXT,           -- 长期记忆摘要
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now() -- 更新时间（UTC）
);

-- 表：reflections（认知重构会话）
CREATE TABLE reflections (
    id                 TEXT PRIMARY KEY,           -- 认知重构记录 ID
    user_id            TEXT NOT NULL REFERENCES users(id), -- 所属用户 ID，关联 users.id
    situation          TEXT NOT NULL,              -- 触发情境
    automatic_thought  TEXT NOT NULL,              -- 自动化思维
    emotion            TEXT,                       -- 当时情绪
    intensity_before   SMALLINT,                   -- 重构前情绪强度（1~5）
    intensity_after    SMALLINT,                   -- 重构后情绪强度（1~5）
    detected_biases    JSONB,                      -- 识别到的认知偏差
    guiding_questions  JSONB,                      -- 引导性提问列表
    alternative_thought TEXT,                      -- 替代性思维
    answers            JSONB,                      -- 用户回答
    status             TEXT NOT NULL DEFAULT 'in_progress', -- 会话状态：in_progress=进行中 | completed=已完成
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now() -- 创建时间（UTC）
);

-- 表：strength_sessions（优势测评会话）
CREATE TABLE strength_sessions (
    id         TEXT PRIMARY KEY,                   -- 测评会话 ID
    user_id    TEXT NOT NULL REFERENCES users(id), -- 所属用户 ID，关联 users.id
    status     TEXT NOT NULL DEFAULT 'in_progress', -- 测评状态：in_progress=进行中 | completed=已完成
    result     JSONB,                              -- 测评结果
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()  -- 创建时间（UTC）
);

-- 表：strength_answers（优势测评答题记录）
CREATE TABLE strength_answers (
    id           TEXT PRIMARY KEY,                 -- 答题记录 ID
    session_id   TEXT NOT NULL REFERENCES strength_sessions(id) ON DELETE CASCADE, -- 所属测评会话 ID，关联 strength_sessions.id
    question_no  INT NOT NULL,                     -- 题号
    question_key TEXT NOT NULL,                    -- 题目键（对应优势维度）
    score        SMALLINT NOT NULL CHECK (score BETWEEN 1 AND 5), -- 得分（1~5）
    answered_at  TIMESTAMPTZ NOT NULL DEFAULT now() -- 作答时间（UTC）
);

-- 表：journal_insights（每日洞察）
-- 异步洞察（每日生成、缓存）
CREATE TABLE journal_insights (
    id          TEXT PRIMARY KEY,          -- 洞察 ID
    user_id     TEXT NOT NULL REFERENCES users(id), -- 所属用户 ID，关联 users.id
    period      TEXT NOT NULL,             -- 统计周期（日期，如 2026-10-20）
    summary     TEXT NOT NULL,             -- 洞察摘要
    patterns    JSONB NOT NULL,            -- 识别到的情绪模式
    generated_at TIMESTAMPTZ NOT NULL DEFAULT now() -- 生成时间（UTC）
);
CREATE UNIQUE INDEX idx_insights_user_period ON journal_insights(user_id, period);

-- 表：prompt_versions（Prompt 版本）
CREATE TABLE prompt_versions (
    id           TEXT PRIMARY KEY,       -- 版本 ID，如 coach@v4
    name         TEXT NOT NULL,          -- Prompt 名称
    version      INT NOT NULL,           -- 版本号
    content_hash TEXT NOT NULL,          -- 内容哈希
    body         TEXT NOT NULL,          -- Prompt 正文
    changelog    TEXT,                   -- 变更说明
    model_scope  TEXT[],                 -- 适用模型范围
    status       TEXT NOT NULL DEFAULT 'draft',  -- 状态：draft=草稿 | active=生效中 | archived=已归档
    eval_scores  JSONB,                  -- 评测得分
    created_by   TEXT,                   -- 创建人
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    UNIQUE (name, version)
);
```

### 2.8 平台升级新增表（Harness / 效果工程 / Java MCP）

平台升级后新增三组表：Harness 运行态与效果工程在 **PostgreSQL 主库**（`db/init_db.py` 的 `Base.metadata.create_all` 自动建表），业务强一致数据在 **MySQL `lumina_business`**（由 `services/mcp-business/src/main/resources/schema.sql` 幂等建表）。

#### 2.8.1 Harness 运行态（PostgreSQL，8 张）

主键均为带前缀短 ID（`w_/s_/t_/m_/tc_/a_`），`turn_events.id` 为自增 BIGSERIAL。

```sql
-- 表：agent_workspaces（工作区：用户/组织隔离的会话与配置容器）
CREATE TABLE agent_workspaces (
    id          TEXT PRIMARY KEY,                 -- 工作区 ID，格式 w_<...>
    owner_id    TEXT NOT NULL,                    -- 归属用户/组织 ID
    name        TEXT NOT NULL DEFAULT 'default',  -- 工作区名称
    description TEXT NOT NULL DEFAULT '',         -- 工作区描述
    config      JSONB NOT NULL DEFAULT '{}',      -- 工作区配置
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(), -- 更新时间（UTC）
    UNIQUE (owner_id, name)
);

-- 表：agent_sessions（Agent 会话）
CREATE TABLE agent_sessions (
    id           TEXT PRIMARY KEY,                -- 会话 ID，格式 s_<...>
    workspace_id TEXT NOT NULL REFERENCES agent_workspaces(id) ON DELETE CASCADE, -- 所属工作区 ID，关联 agent_workspaces.id
    user_id      TEXT NOT NULL,                   -- 所属用户 ID
    title        TEXT,                            -- 会话标题
    status       TEXT NOT NULL DEFAULT 'active',  -- 会话状态：active=活跃 | archived=已归档
    meta         JSONB NOT NULL DEFAULT '{}',     -- 会话扩展元数据
    turn_count   INT NOT NULL DEFAULT 0,          -- Turn 数量
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间（UTC）
);
CREATE INDEX idx_agent_sessions_workspace_time ON agent_sessions(workspace_id, updated_at);
CREATE INDEX idx_agent_sessions_user_time ON agent_sessions(user_id, updated_at);

-- 表：agent_turns（Turn：一次完整的「输入 → 编排执行 → 输出」单元）
CREATE TABLE agent_turns (
    id               TEXT PRIMARY KEY,            -- Turn ID，格式 t_<...>
    session_id       TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE, -- 所属会话 ID，关联 agent_sessions.id
    workspace_id     TEXT NOT NULL,               -- 所属工作区 ID
    user_id          TEXT NOT NULL,               -- 所属用户 ID
    status           TEXT NOT NULL DEFAULT 'pending',
    -- 状态：pending=待执行 | running=执行中 | waiting_tool=等待工具 | waiting_human=等待人工 |
    --       succeeded=成功 | failed=失败 | cancelled=已取消 | timed_out=已超时
    mode             TEXT NOT NULL DEFAULT 'sync',    -- 执行模式：sync=同步 | async=异步 | stream=流式
    input            JSONB NOT NULL DEFAULT '{}',     -- 输入参数
    output           JSONB,                           -- 输出结果
    error            JSONB,                           -- 错误信息
    idempotency_key  TEXT,                            -- 幂等键
    request_hash     TEXT,                            -- 请求哈希
    parent_turn_id   TEXT,                            -- 父 Turn ID
    retry_of         TEXT,                            -- 重试来源 Turn ID
    deadline_at      TIMESTAMPTZ,                     -- 截止时间（UTC）
    started_at       TIMESTAMPTZ,                     -- 开始时间（UTC）
    finished_at      TIMESTAMPTZ,                     -- 结束时间（UTC）
    cancel_requested BOOLEAN NOT NULL DEFAULT false,  -- 是否已请求取消
    retry_count      INT NOT NULL DEFAULT 0,          -- 已重试次数
    max_retries      INT NOT NULL DEFAULT 2,          -- 最大重试次数
    current_step     TEXT,                            -- 当前执行步骤
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间（UTC）
);
CREATE UNIQUE INDEX uq_agent_turns_idempotency ON agent_turns(session_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- 表：agent_messages（Turn 内消息：用户输入 / 助手回复 / 工具结果）
CREATE TABLE agent_messages (
    id         TEXT PRIMARY KEY,                  -- 消息 ID，格式 m_<...>
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE, -- 所属会话 ID，关联 agent_sessions.id
    turn_id    TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE, -- 所属 Turn ID，关联 agent_turns.id
    user_id    TEXT NOT NULL,                     -- 所属用户 ID
    role       TEXT NOT NULL,                     -- 消息角色：user=用户 | assistant=助手 | tool=工具
    content    TEXT NOT NULL DEFAULT '',          -- 消息正文
    sections   JSONB,                             -- 四段式回复结构
    citations  JSONB,                             -- 引用列表
    safety     JSONB,                             -- 安全判定结果
    meta       JSONB NOT NULL DEFAULT '{}',       -- 扩展元数据
    created_at TIMESTAMPTZ NOT NULL DEFAULT now() -- 创建时间（UTC）
);

-- 表：agent_tool_calls（工具调用：内置工具与远程 MCP 工具统一建模）
CREATE TABLE agent_tool_calls (
    id              TEXT PRIMARY KEY,             -- 工具调用 ID，格式 tc_<...>
    turn_id         TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE, -- 所属 Turn ID，关联 agent_turns.id
    session_id      TEXT NOT NULL,                -- 所属会话 ID
    tool_name       TEXT NOT NULL,                -- 工具名称
    provider        TEXT NOT NULL DEFAULT 'builtin', -- 工具来源：builtin=内置工具 | mcp=远程 MCP 工具
    request         JSONB NOT NULL DEFAULT '{}',  -- 请求参数
    response        JSONB,                        -- 响应结果
    status          TEXT NOT NULL DEFAULT 'pending', -- 状态：pending=待执行 | running=执行中 | succeeded=成功 | failed=失败 | timed_out=已超时
    error           TEXT,                         -- 错误信息
    attempt         INT NOT NULL DEFAULT 1,       -- 第几次尝试
    latency_ms      INT,                          -- 调用耗时（毫秒）
    idempotency_key TEXT,                         -- 幂等键
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    started_at      TIMESTAMPTZ,                  -- 开始时间（UTC）
    finished_at     TIMESTAMPTZ                   -- 结束时间（UTC）
);
CREATE UNIQUE INDEX uq_agent_tool_calls_idempotency ON agent_tool_calls(turn_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- 表：agent_artifacts（结构化产物：回答、微行动计划、相似案例、人工审核结论等）
CREATE TABLE agent_artifacts (
    id         TEXT PRIMARY KEY,                  -- 产物 ID，格式 a_<...>
    turn_id    TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE, -- 所属 Turn ID，关联 agent_turns.id
    session_id TEXT NOT NULL,                     -- 所属会话 ID
    kind       TEXT NOT NULL,                     -- 产物类型
    name       TEXT NOT NULL DEFAULT '',          -- 产物名称
    content    TEXT NOT NULL DEFAULT '',          -- 产物内容
    mime_type  TEXT NOT NULL DEFAULT 'text/plain', -- MIME 类型
    meta       JSONB NOT NULL DEFAULT '{}',       -- 扩展元数据
    created_at TIMESTAMPTZ NOT NULL DEFAULT now() -- 创建时间（UTC）
);

-- 表：turn_events（append-only 事件日志：SSE 实时推送与 Last-Event-ID 重放的事实来源）
CREATE TABLE turn_events (
    id         BIGSERIAL PRIMARY KEY,             -- 自增事件 ID
    turn_id    TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE, -- 所属 Turn ID，关联 agent_turns.id
    seq        INT NOT NULL,                      -- Turn 内事件序号
    event_type TEXT NOT NULL,                     -- 事件类型
    payload    JSONB NOT NULL DEFAULT '{}',       -- 事件负载
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    UNIQUE (turn_id, seq)
);

-- 表：turn_checkpoints（节点级状态快照：断点恢复与失败重试的依据）
CREATE TABLE turn_checkpoints (
    id         TEXT PRIMARY KEY,                  -- 检查点 ID
    turn_id    TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE, -- 所属 Turn ID，关联 agent_turns.id
    session_id TEXT NOT NULL,                     -- 所属会话 ID
    step       TEXT NOT NULL,                     -- 步骤名称
    state      JSONB NOT NULL DEFAULT '{}',       -- 步骤状态快照
    created_at TIMESTAMPTZ NOT NULL DEFAULT now() -- 创建时间（UTC）
);
```

#### 2.8.2 效果工程（PostgreSQL，4 张）

```sql
-- 表：similar_cases（相似案例库：案例级 few-shot 参考，带来源与质量分）
CREATE TABLE similar_cases (
    id            TEXT PRIMARY KEY,               -- 案例 ID
    title         TEXT NOT NULL,                  -- 案例标题
    scenario      TEXT NOT NULL DEFAULT 'general', -- 适用场景
    tags          TEXT[] NOT NULL DEFAULT '{}',   -- 标签（GIN 索引）
    input_text    TEXT NOT NULL,                  -- 用户输入示例
    answer_text   TEXT NOT NULL,                  -- 参考回答
    outcome       TEXT NOT NULL DEFAULT 'helpful', -- 效果评价：helpful=有效 | neutral=一般 | ineffective=无效
    quality_score REAL NOT NULL DEFAULT 0.8,      -- 质量分（0~1）
    source        TEXT NOT NULL DEFAULT 'curated', -- 来源
    embedding     vector(1024),                   -- 文本向量（1024 维）
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间（UTC）
);

-- 表：hitl_reviews（人工审核队列：低置信度 / 高风险 / 强制审核时生成）
CREATE TABLE hitl_reviews (
    id              TEXT PRIMARY KEY,             -- 审核记录 ID
    turn_id         TEXT NOT NULL,                -- 关联 Turn ID
    session_id      TEXT NOT NULL,                -- 关联会话 ID
    user_id         TEXT NOT NULL,                -- 关联用户 ID
    message_id      TEXT,                         -- 关联消息 ID
    reason          TEXT NOT NULL DEFAULT '',     -- 进入人工审核的原因
    status          TEXT NOT NULL DEFAULT 'pending', -- 审核状态：pending=待审核 | approved=已通过 | rejected=已驳回 | expired=已过期
    confidence      REAL NOT NULL DEFAULT 0.0,    -- 置信度（0~1）
    confidence_band TEXT NOT NULL DEFAULT 'low',  -- 置信度区间
    risk_level      TEXT NOT NULL DEFAULT 'low',  -- 风险等级
    tags            TEXT[] NOT NULL DEFAULT '{}', -- 标签
    assessment      JSONB NOT NULL DEFAULT '{}',  -- 评估详情
    reviewer_id     TEXT,                         -- 审核人 ID
    note            TEXT,                         -- 审核备注
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    reviewed_at     TIMESTAMPTZ                   -- 审核完成时间（UTC）
);

-- 表：feature_flags（灰度开关）
CREATE TABLE feature_flags (
    key             TEXT PRIMARY KEY,             -- 开关键
    description     TEXT NOT NULL DEFAULT '',     -- 开关说明
    enabled         BOOLEAN NOT NULL DEFAULT true, -- 是否启用
    rollout_percent INT NOT NULL DEFAULT 100,     -- 灰度放量比例（0~100）
    variants        JSONB NOT NULL DEFAULT '{}',  -- 变体配置
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now() -- 更新时间（UTC）
);

-- 表：flag_assignments（灰度分桶落库：记录某个 Turn 最终命中的变体）
CREATE TABLE flag_assignments (
    id         TEXT PRIMARY KEY,                  -- 分配记录 ID
    flag_key   TEXT NOT NULL,                     -- 开关键
    user_id    TEXT NOT NULL,                     -- 用户 ID
    variant    TEXT NOT NULL,                     -- 命中的变体
    turn_id    TEXT NOT NULL,                     -- 关联 Turn ID
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), -- 创建时间（UTC）
    UNIQUE (flag_key, turn_id)
);
```

#### 2.8.3 Java MCP 业务库（MySQL 8.4 `lumina_business`，5 张）

权威定义见 [`services/mcp-business/src/main/resources/schema.sql`](../services/mcp-business/src/main/resources/schema.sql)，启动时幂等建表，表与字段均带中文注释；Python 侧只通过 MCP 工具读写。

| 表名（中文说明） | 作用 | 全部列与约束（中文注释） |
| --- | --- | --- |
| `commitments`（用户承诺） | 微行动承诺与履约状态跟踪 | `id`（承诺 ID，主键，`cm_` 前缀）、`user_id`（用户 ID）、`session_id`（来源会话 ID）、`turn_id`（来源 Turn ID）、`title`（承诺标题）、`action_text`（微行动内容）、`due_at`（截止时间）、`status`（状态：CREATED=已创建 \| SCHEDULED=已排期 \| IN_PROGRESS=进行中 \| COMPLETED=已完成 \| CANCELLED=已取消 \| EXPIRED=已过期）、`version`（乐观锁版本号）、`created_at`（创建时间）、`updated_at`（更新时间）；索引：`(user_id, status)`、`(status, due_at)` |
| `consult_bookings`（咨询预约） | 心理咨询/倾诉预约与状态流转 | `id`（预约 ID，主键，`bk_` 前缀）、`user_id`（用户 ID）、`session_id`（来源会话 ID）、`turn_id`（来源 Turn ID）、`counselor_id`（咨询师 ID）、`slot_time`（预约时段）、`topic`（咨询主题）、`status`（状态：PENDING=待确认 \| CONFIRMED=已确认 \| COMPLETED=已完成 \| CANCELLED=已取消 \| NO_SHOW=爽约 \| EXPIRED=已过期）、`reason`（状态变更原因，如取消/对账标记）、`version`（乐观锁版本号）、`created_at`（创建时间）、`updated_at`（更新时间）；索引：`(user_id, status)`、`(status, slot_time)` |
| `idempotency_records`（幂等记录） | MCP 工具调用幂等保障（同键同参回放，同键异参冲突） | 联合主键 `(scope, idem_key)`（幂等作用域 + 幂等键）、`request_hash`（请求参数规范哈希）、`response_json`（首次调用的响应 JSON）、`created_at`（创建时间） |
| `outbox_events`（Outbox 事件） | Outbox 事务消息：业务变更同事务落库，异步投递 RabbitMQ | `id`（事件 ID，主键，`evt_` 前缀）、`aggregate_type`（聚合类型：commitment/booking）、`aggregate_id`（聚合 ID）、`event_type`（事件类型，如 commitment.created / booking.status_changed）、`payload_json`（事件负载 JSON，含事件信封）、`status`（投递状态：PENDING=待投递 \| PUBLISHED=已投递 \| DEAD=死信）、`attempts`（已尝试次数）、`last_error`（最近一次失败原因）、`created_at`（创建时间）、`next_retry_at`（下次重试时间）、`published_at`（投递完成时间）；索引：`(status, next_retry_at)`、`(aggregate_type, aggregate_id)` |
| `reconciliation_runs`（对账执行记录） | 对账任务执行报告留档（过期清理、Outbox 补投） | `id`（对账记录 ID，主键，`rec_` 前缀）、`trigger_source`（触发来源：scheduler=定时任务 \| mcp_tool=工具调用）、`report_json`（对账报告 JSON）、`created_at`（创建时间） |

---

## 3. 关键查询

### 3.1 近 N 天情绪上下文（Agent 每次对话都要用，必须快）

```sql
WITH recent AS (
    SELECT emotion, intensity, tags, occurred_at
    FROM journal_entries
    WHERE user_id = :uid AND occurred_at >= now() - (:days || ' days')::interval
)
SELECT
    round(avg(intensity)::numeric, 2)                AS avg_intensity,
    count(*)                                          AS entry_count,
    count(DISTINCT occurred_at::date)                 AS active_days,
    mode() WITHIN GROUP (ORDER BY emotion)            AS dominant_emotion,
    array_agg(DISTINCT t)                             AS all_tags
FROM recent, LATERAL unnest(tags) AS t;
```

配套 Redis 缓存：`journal:ctx:{user_id}:{days}` TTL 300s，打卡后主动失效。

### 3.2 情绪趋势

```sql
SELECT
    occurred_at::date                          AS day,
    round(avg(intensity)::numeric, 2)          AS avg_intensity,
    count(*)                                   AS entries,
    mode() WITHIN GROUP (ORDER BY emotion)     AS dominant_emotion
FROM journal_entries
WHERE user_id = :uid AND occurred_at >= now() - interval '30 days'
GROUP BY 1
ORDER BY 1;
```

### 3.3 成本归因

```sql
SELECT
    feature,
    count(*)                                   AS calls,
    sum(prompt_tokens + completion_tokens)     AS tokens,
    sum(cost_cny)                              AS cost_cny,
    round(100.0 * sum(cost_cny) / sum(sum(cost_cny)) OVER (), 1) AS ratio_pct
FROM llm_calls
WHERE created_at >= now() - interval '7 days'
GROUP BY 1
ORDER BY cost_cny DESC;
```

### 3.4 BadCase 周报

```sql
SELECT
    category,
    priority,
    status,
    count(*) AS n
FROM bad_cases
WHERE created_at >= now() - interval '7 days'
GROUP BY ROLLUP(category, priority, status);
```

---

## 4. 数据治理

### 4.1 保留策略

| 数据 | 保留期 | 依据 |
| --- | --- | --- |
| 情绪打卡/对话 | 用户账户存续期 + 30 天 | 用户可随时删除 |
| `llm_calls` 明细 | 90 天 | 成本分析需要，更细粒度无必要 |
| 成本聚合统计 | 永久（去标识化） | 长期趋势 |
| BadCase 中的用户内容 | 30 天后脱敏为摘要 | 归因需要原文，修复后不需要 |
| 会话摘要 | 随会话 | — |
| 备份 | 30 天滚动 | — |

### 4.2 脱敏

```python
# app/core/pii.py
PII_PATTERNS = [
    (re.compile(r"1[3-9]\d{9}"), "PHONE"),
    (re.compile(r"\d{17}[\dXx]"), "ID_CARD"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "EMAIL"),
    (re.compile(r"(微信|wechat|vx|wx)[:：\s]*[A-Za-z0-9_-]{5,}"), "WECHAT_ID"),
    (re.compile(r"\d{1,4}号?楼|\d+单元|\d+室"), "ADDRESS"),
]
```

落库前统一执行，替换为 `[PHONE]` 等占位符。`llm_calls` 不存 prompt 原文（只存 token 数与版本号），从源头避免泄漏。

### 4.3 用户数据导出与删除

- `GET /me/export` → 生成 JSON + CSV，打包为对象存储中的短期签名 URL（24h 有效）
- `DELETE /me/account` →
  1. 立即置 `users.status='deleted'`，所有查询路径过滤该状态
  2. 异步删除关联行（分批，避免长事务锁表）
  3. 记录到 `deletion_queue`，由定时任务扫描备份并在 30 天内清除

### 4.4 多租户与越权防护

- 所有业务表带 `user_id`，仓储层**强制**注入过滤条件（不提供不带 user_id 的查询方法）
- 单元测试中有一条专门的"越权访问"测试集，覆盖所有按 id 查询资源的接口
