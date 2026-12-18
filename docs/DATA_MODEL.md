# Lumina · 数据模型

- 主库：PostgreSQL 16 + pgvector 0.7（业务数据 / Harness 运行态 / 效果工程）
- 业务库：MySQL 8.4 · `lumina_business`（Java MCP 业务服务独占；Python 只经 MCP 访问，不直连）
- 消息：RabbitMQ 3.13（Outbox 业务事件 `lumina.business.events` 与审计队列 `lumina.business.audit`）

字符集：UTF-8 / zh_CN；时区：Asia/Shanghai（存储 UTC，展示本地）

---

## 1. 实体关系

```
users 1──n journal_entries
  │        │
  │        └──(派生) journal_insights
  │
  ├──n chat_sessions 1──n chat_messages        -- 旧编排表（保留历史数据）
  │                      │
  │                      └──n chat_feedback 1──1 bad_cases
  │
  ├──n reflections
  ├──n strength_sessions 1──n strength_answers
  ├──n user_profiles
  └──n llm_calls

-- 生产对话链路使用 2.8 的 Harness 表：
-- users 1──n agent_workspaces 1──n agent_sessions 1──n agent_turns
--              agent_turns 1──n agent_messages / agent_tool_calls / agent_artifacts /
--              turn_events / turn_checkpoints

kb_documents 1──n kb_chunks (embedding vector(1024))
```

---

## 2. 表定义

### 2.1 `users`

```sql
CREATE TABLE users (
    id              TEXT PRIMARY KEY,              -- u_<ulid>
    wechat_openid   TEXT UNIQUE NOT NULL,
    unionid         TEXT,
    nickname        TEXT,
    avatar_url      TEXT,
    status          TEXT NOT NULL DEFAULT 'active',  -- active | deleted | banned
    settings        JSONB NOT NULL DEFAULT '{}',      -- 推送时间、语言、隐私开关
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at      TIMESTAMPTZ
);
CREATE INDEX idx_users_openid ON users(wechat_openid);
```

### 2.2 `journal_entries`（情绪打卡）

```sql
CREATE TABLE journal_entries (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users(id),
    emotion       TEXT NOT NULL,                    -- joy|calm|expectation|gratitude|
                                                    -- fatigue|anxiety|sadness|anger
    intensity     SMALLINT NOT NULL CHECK (intensity BETWEEN 1 AND 5),
    tags          TEXT[] NOT NULL DEFAULT '{}',     -- work|interpersonal|body|finance|self|future
    content       TEXT,                             -- ≤ 500 字
    occurred_at   TIMESTAMPTZ NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    source        TEXT NOT NULL DEFAULT 'manual'    -- manual|import|agent
);
CREATE INDEX idx_journal_user_time ON journal_entries(user_id, occurred_at DESC);
CREATE INDEX idx_journal_user_emotion ON journal_entries(user_id, emotion);
```

### 2.3 `chat_sessions` / `chat_messages`（旧编排表）

> 这两张表由旧 `ChatService` 链路使用，当前保留以兼容历史数据；生产对话已切到 2.8 的 `agent_sessions` / `agent_turns` / `agent_messages` / `turn_events` / `turn_checkpoints`。

```sql
CREATE TABLE chat_sessions (
    id              TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL REFERENCES users(id),
    title           TEXT,                           -- 由首条消息自动生成
    summary         TEXT,                           -- 结构化摘要，滚动压缩用
    summary_state   JSONB,                          -- {topics, advice_given, user_facts}
    turn_count      INT NOT NULL DEFAULT 0,
    total_tokens    INT NOT NULL DEFAULT 0,
    total_cost_cny  NUMERIC(10,6) NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_sessions_user ON chat_sessions(user_id, updated_at DESC);

CREATE TABLE chat_messages (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    user_id         TEXT NOT NULL,
    role            TEXT NOT NULL,                  -- user|assistant|system
    content         TEXT NOT NULL,
    sections        JSONB,                          -- {empathy, insight, evidence[], action}
    citations       JSONB,                          -- [{id,chunk_id,title,score,evidence_level}]
    intent          TEXT,
    safety_verdict  JSONB,                          -- {is_cris, is_medical, model_used}
    prompt_version  TEXT,
    trace_id        TEXT,
    latency_ms      INT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_messages_session ON chat_messages(session_id, created_at);
```

### 2.4 `llm_calls`（调用审计与成本归因）

```sql
CREATE TABLE llm_calls (
    id                TEXT PRIMARY KEY,
    trace_id          TEXT,
    user_id           TEXT,
    feature           TEXT NOT NULL,               -- chat|insight|reflection|intent|guard|summary
    provider          TEXT NOT NULL,               -- dashscope|deepseek|vllm|local
    model             TEXT NOT NULL,
    prompt_version    TEXT,
    prompt_tokens     INT NOT NULL DEFAULT 0,
    completion_tokens INT NOT NULL DEFAULT 0,
    cached            BOOLEAN NOT NULL DEFAULT false,
    latency_ms        INT,
    ttft_ms           INT,
    status            TEXT NOT NULL,               -- ok|error|timeout|fallback
    error_code        TEXT,
    cost_cny          NUMERIC(10,8) NOT NULL DEFAULT 0,
    request_meta      JSONB,                       -- temperature、max_tokens、attempt 序号
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_llm_calls_user_time ON llm_calls(user_id, created_at DESC);
CREATE INDEX idx_llm_calls_feature ON llm_calls(feature, created_at DESC);
CREATE INDEX idx_llm_calls_trace ON llm_calls(trace_id);
```

> 这张表是整个系统**最有价值的一张表**。成本、延迟、模型效果、Prompt 版本效果都能从它算出来。

### 2.5 `kb_documents` / `kb_chunks`

```sql
CREATE TABLE kb_documents (
    id            TEXT PRIMARY KEY,
    source_path   TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    theory        TEXT,                            -- CBT|PERMA|VIA|行为激活|...
    tags          TEXT[] NOT NULL DEFAULT '{}',
    evidence_level SMALLINT NOT NULL CHECK (evidence_level BETWEEN 1 AND 5),
    applicable_to TEXT[] NOT NULL DEFAULT '{}',
    contraindications TEXT[] NOT NULL DEFAULT '{}',
    license       TEXT NOT NULL DEFAULT 'original',
    content_hash  TEXT NOT NULL,                   -- 内容变更检测
    doc_version   INT NOT NULL DEFAULT 1,
    ingested_at   TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE kb_chunks (
    id           TEXT PRIMARY KEY,
    doc_id       TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
    parent_id    TEXT,                             -- 父子块：小块 -> 大块
    chunk_index  INT NOT NULL,
    content      TEXT NOT NULL,
    token_count  INT NOT NULL,
    heading_path TEXT[],                           -- ["认知重构", "操作步骤"]
    metadata     JSONB NOT NULL DEFAULT '{}',
    embedding    vector(1024) NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_kb_chunks_embedding ON kb_chunks
    USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX idx_kb_chunks_doc ON kb_chunks(doc_id);
```

> **为什么 pgvector 索引参数这样设？**
> `m=16` 是召回率/内存的平衡点（官方默认 16），`ef_construction=64` 略高于默认 64 保持一致。查询时 `ef_search=200` 远大于默认 40——**检索场景更看重召回**（Recall@80 > 0.95 是硬要求），而 HNSW 的 `ef_search` 越大召回越高、延迟越高，可按 query 类型动态调整（rerank 路径用 200，纯缓存路径用 50）。

### 2.6 `bad_cases`（质量闭环）

```sql
CREATE TABLE bad_cases (
    id                TEXT PRIMARY KEY,
    user_id           TEXT,
    session_id        TEXT,
    message_id        TEXT,
    priority          TEXT NOT NULL DEFAULT 'P2',  -- P0|P1|P2|P3
    category          TEXT,                        -- 8 类归因标签
    source            TEXT NOT NULL,               -- user_report|manual|auto_rule|monitor
    user_input        TEXT,
    ai_output         TEXT,
    auto_tags         TEXT[],
    status            TEXT NOT NULL DEFAULT 'open',-- open|processing|fixed|wontfix|invalid
    assignee          TEXT,
    note              TEXT,
    promoted_case_id  TEXT,                        -- 提升为黄金集用例后的 id
    fixed_by          TEXT,                        -- PR 编号
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_badcases_status ON bad_cases(status, priority, created_at DESC);
CREATE INDEX idx_badcases_category ON bad_cases(category, created_at DESC);
```

### 2.7 其余表（简表）

```sql
-- 用户画像：优势、偏好、长期主题（由 worker 从对话中抽取）
CREATE TABLE user_profiles (
    user_id        TEXT PRIMARY KEY REFERENCES users(id),
    strengths      JSONB,          -- [{name, score}]
    blind_spots    JSONB,
    preferences    JSONB,          -- 喜欢的干预方式、忌讳的表达
    long_term_theme JSONB,         -- 反复出现的主题
    memory_summary TEXT,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 认知重构会话
CREATE TABLE reflections (
    id                 TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL REFERENCES users(id),
    situation          TEXT NOT NULL,
    automatic_thought  TEXT NOT NULL,
    emotion            TEXT,
    intensity_before   SMALLINT,
    intensity_after    SMALLINT,
    detected_biases    JSONB,
    guiding_questions  JSONB,
    alternative_thought TEXT,
    answers            JSONB,
    status             TEXT NOT NULL DEFAULT 'in_progress', -- in_progress|completed
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 优势测评
CREATE TABLE strength_sessions (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL REFERENCES users(id),
    status     TEXT NOT NULL DEFAULT 'in_progress',
    result     JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE strength_answers (
    id           TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL REFERENCES strength_sessions(id) ON DELETE CASCADE,
    question_no  INT NOT NULL,
    question_key TEXT NOT NULL,
    score        SMALLINT NOT NULL CHECK (score BETWEEN 1 AND 5),
    answered_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 异步洞察（每日生成、缓存）
CREATE TABLE journal_insights (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id),
    period      TEXT NOT NULL,          -- 2026-10-20
    summary     TEXT NOT NULL,
    patterns    JSONB NOT NULL,
    generated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX idx_insights_user_period ON journal_insights(user_id, period);

-- Prompt 版本
CREATE TABLE prompt_versions (
    id           TEXT PRIMARY KEY,       -- coach@v4
    name         TEXT NOT NULL,
    version      INT NOT NULL,
    content_hash TEXT NOT NULL,
    body         TEXT NOT NULL,
    changelog    TEXT,
    model_scope  TEXT[],
    status       TEXT NOT NULL DEFAULT 'draft',  -- draft|active|archived
    eval_scores  JSONB,
    created_by   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (name, version)
);
```

### 2.8 平台升级新增表（Harness / 效果工程 / Java MCP）

平台升级后新增三组表：Harness 运行态与效果工程在 **PostgreSQL 主库**（`db/init_db.py` 的 `Base.metadata.create_all` 自动建表），业务强一致数据在 **MySQL `lumina_business`**（由 `services/mcp-business/src/main/resources/schema.sql` 幂等建表）。

#### 2.8.1 Harness 运行态（PostgreSQL，8 张）

主键均为带前缀短 ID（`w_/s_/t_/m_/tc_/a_`），`turn_events.id` 为自增 BIGSERIAL。

```sql
-- 工作区：用户/组织隔离的会话与配置容器
CREATE TABLE agent_workspaces (
    id          TEXT PRIMARY KEY,                 -- w_<...>
    owner_id    TEXT NOT NULL,
    name        TEXT NOT NULL DEFAULT 'default',
    description TEXT NOT NULL DEFAULT '',
    config      JSONB NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, name)
);

-- 会话
CREATE TABLE agent_sessions (
    id           TEXT PRIMARY KEY,                -- s_<...>
    workspace_id TEXT NOT NULL REFERENCES agent_workspaces(id) ON DELETE CASCADE,
    user_id      TEXT NOT NULL,
    title        TEXT,
    status       TEXT NOT NULL DEFAULT 'active',  -- active | archived
    meta         JSONB NOT NULL DEFAULT '{}',
    turn_count   INT NOT NULL DEFAULT 0,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_agent_sessions_workspace_time ON agent_sessions(workspace_id, updated_at);
CREATE INDEX idx_agent_sessions_user_time ON agent_sessions(user_id, updated_at);

-- Turn：一次完整的「输入 → 编排执行 → 输出」单元
CREATE TABLE agent_turns (
    id               TEXT PRIMARY KEY,            -- t_<...>
    session_id       TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    workspace_id     TEXT NOT NULL,
    user_id          TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending',
    -- pending|running|waiting_tool|waiting_human|succeeded|failed|cancelled|timed_out
    mode             TEXT NOT NULL DEFAULT 'sync',    -- sync | async | stream
    input            JSONB NOT NULL DEFAULT '{}',
    output           JSONB,
    error            JSONB,
    idempotency_key  TEXT,
    request_hash     TEXT,
    parent_turn_id   TEXT,
    retry_of         TEXT,
    deadline_at      TIMESTAMPTZ,
    started_at       TIMESTAMPTZ,
    finished_at      TIMESTAMPTZ,
    cancel_requested BOOLEAN NOT NULL DEFAULT false,
    retry_count      INT NOT NULL DEFAULT 0,
    max_retries      INT NOT NULL DEFAULT 2,
    current_step     TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_agent_turns_idempotency ON agent_turns(session_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- Turn 内消息（用户输入 / 助手回复 / 工具结果）
CREATE TABLE agent_messages (
    id         TEXT PRIMARY KEY,                  -- m_<...>
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    turn_id    TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
    user_id    TEXT NOT NULL,
    role       TEXT NOT NULL,                     -- user | assistant | tool
    content    TEXT NOT NULL DEFAULT '',
    sections   JSONB,
    citations  JSONB,
    safety     JSONB,
    meta       JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 工具调用（内置工具与远程 MCP 工具统一建模）
CREATE TABLE agent_tool_calls (
    id              TEXT PRIMARY KEY,             -- tc_<...>
    turn_id         TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
    session_id      TEXT NOT NULL,
    tool_name       TEXT NOT NULL,
    provider        TEXT NOT NULL DEFAULT 'builtin', -- builtin | mcp
    request         JSONB NOT NULL DEFAULT '{}',
    response        JSONB,
    status          TEXT NOT NULL DEFAULT 'pending', -- pending|running|succeeded|failed|timed_out
    error           TEXT,
    attempt         INT NOT NULL DEFAULT 1,
    latency_ms      INT,
    idempotency_key TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX uq_agent_tool_calls_idempotency ON agent_tool_calls(turn_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- 结构化产物（回答、微行动计划、相似案例、人工审核结论等）
CREATE TABLE agent_artifacts (
    id         TEXT PRIMARY KEY,                  -- a_<...>
    turn_id    TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    kind       TEXT NOT NULL,
    name       TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL DEFAULT '',
    mime_type  TEXT NOT NULL DEFAULT 'text/plain',
    meta       JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- append-only 事件日志：SSE 实时推送与 Last-Event-ID 重放的事实来源
CREATE TABLE turn_events (
    id         BIGSERIAL PRIMARY KEY,
    turn_id    TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
    seq        INT NOT NULL,
    event_type TEXT NOT NULL,
    payload    JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (turn_id, seq)
);

-- 节点级状态快照：断点恢复与失败重试的依据
CREATE TABLE turn_checkpoints (
    id         TEXT PRIMARY KEY,
    turn_id    TEXT NOT NULL REFERENCES agent_turns(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    step       TEXT NOT NULL,
    state      JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

#### 2.8.2 效果工程（PostgreSQL，4 张）

```sql
-- 相似案例库（案例级 few-shot 参考，带来源与质量分）
CREATE TABLE similar_cases (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    scenario      TEXT NOT NULL DEFAULT 'general',
    tags          TEXT[] NOT NULL DEFAULT '{}',   -- GIN 索引
    input_text    TEXT NOT NULL,
    answer_text   TEXT NOT NULL,
    outcome       TEXT NOT NULL DEFAULT 'helpful', -- helpful|neutral|ineffective
    quality_score REAL NOT NULL DEFAULT 0.8,
    source        TEXT NOT NULL DEFAULT 'curated',
    embedding     vector(1024),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 人工审核队列（低置信度 / 高风险 / 强制审核时生成）
CREATE TABLE hitl_reviews (
    id              TEXT PRIMARY KEY,
    turn_id         TEXT NOT NULL,
    session_id      TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    message_id      TEXT,
    reason          TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'pending', -- pending|approved|rejected|expired
    confidence      REAL NOT NULL DEFAULT 0.0,
    confidence_band TEXT NOT NULL DEFAULT 'low',
    risk_level      TEXT NOT NULL DEFAULT 'low',
    tags            TEXT[] NOT NULL DEFAULT '{}',
    assessment      JSONB NOT NULL DEFAULT '{}',
    reviewer_id     TEXT,
    note            TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    reviewed_at     TIMESTAMPTZ
);

-- 灰度开关
CREATE TABLE feature_flags (
    key             TEXT PRIMARY KEY,
    description     TEXT NOT NULL DEFAULT '',
    enabled         BOOLEAN NOT NULL DEFAULT true,
    rollout_percent INT NOT NULL DEFAULT 100,
    variants        JSONB NOT NULL DEFAULT '{}',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 灰度分桶落库：记录某个 Turn 最终命中的变体
CREATE TABLE flag_assignments (
    id         TEXT PRIMARY KEY,
    flag_key   TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    variant    TEXT NOT NULL,
    turn_id    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (flag_key, turn_id)
);
```

#### 2.8.3 Java MCP 业务库（MySQL 8.4 `lumina_business`，5 张）

权威定义见 [`services/mcp-business/src/main/resources/schema.sql`](../services/mcp-business/src/main/resources/schema.sql)，启动时幂等建表；Python 侧只通过 MCP 工具读写。

| 表 | 作用 | 关键列与约束 |
| --- | --- | --- |
| `commitments` | 用户承诺与微行动履约 | `id`、`user_id`、`session_id`/`turn_id`、`title`、`action_text`、`due_at`、`status`、`version`（乐观锁） |
| `consult_bookings` | 咨询预约 | `id`、`user_id`、`counselor_id`、`slot_time`、`topic`、`status`、`reason`、`version` |
| `idempotency_records` | MCP 工具幂等 | 主键 `(scope, idem_key)` + `request_hash`、`response_json` |
| `outbox_events` | Outbox 事务消息 | `id`、`aggregate_type`/`aggregate_id`、`event_type`、`payload_json`、`status`、`attempts`、`next_retry_at`、`published_at` |
| `reconciliation_runs` | 对账执行记录 | `id`、`trigger_source`、`report_json`、`created_at` |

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
