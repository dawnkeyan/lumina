-- Lumina MCP 业务服务表结构（MySQL 8，幂等建表）

-- 表：commitments（用户承诺：微行动承诺与履约跟踪）
CREATE TABLE IF NOT EXISTS commitments (
    id          VARCHAR(64) NOT NULL PRIMARY KEY,   -- 承诺 ID（主键，cm_ 前缀）
    user_id     VARCHAR(64) NOT NULL,               -- 用户 ID
    session_id  VARCHAR(64) NULL,                   -- 来源会话 ID
    turn_id     VARCHAR(64) NULL,                   -- 来源 Turn ID
    title       VARCHAR(200) NOT NULL,              -- 承诺标题
    action_text VARCHAR(1000) NOT NULL,             -- 微行动内容
    due_at      DATETIME(6) NULL,                   -- 截止时间（UTC）
    status      VARCHAR(24) NOT NULL,               -- 状态：CREATED=已创建 | SCHEDULED=已排期 | IN_PROGRESS=进行中 | COMPLETED=已完成 | CANCELLED=已取消 | EXPIRED=已过期
    version     INT NOT NULL DEFAULT 0,             -- 乐观锁版本号
    created_at  DATETIME(6) NOT NULL,               -- 创建时间（UTC）
    updated_at  DATETIME(6) NOT NULL,               -- 更新时间（UTC）
    KEY idx_commitments_user_status (user_id, status),  -- 索引：按用户 + 状态查询
    KEY idx_commitments_status_due (status, due_at)     -- 索引：对账扫描到期未完成承诺
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;

-- 表：consult_bookings（咨询预约：心理咨询/倾诉预约与状态流转）
CREATE TABLE IF NOT EXISTS consult_bookings (
    id           VARCHAR(64) NOT NULL PRIMARY KEY,  -- 预约 ID（主键，bk_ 前缀）
    user_id      VARCHAR(64) NOT NULL,              -- 用户 ID
    session_id   VARCHAR(64) NULL,                  -- 来源会话 ID
    turn_id      VARCHAR(64) NULL,                  -- 来源 Turn ID
    counselor_id VARCHAR(64) NOT NULL,              -- 咨询师 ID
    slot_time    DATETIME(6) NOT NULL,              -- 预约时段（UTC）
    topic        VARCHAR(500) NULL,                 -- 咨询主题
    status       VARCHAR(24) NOT NULL,              -- 状态：PENDING=待确认 | CONFIRMED=已确认 | COMPLETED=已完成 | CANCELLED=已取消 | NO_SHOW=爽约 | EXPIRED=已过期
    reason       VARCHAR(500) NULL,                 -- 状态变更原因（取消原因 / 对账标记等）
    version      INT NOT NULL DEFAULT 0,            -- 乐观锁版本号
    created_at   DATETIME(6) NOT NULL,              -- 创建时间（UTC）
    updated_at   DATETIME(6) NOT NULL,              -- 更新时间（UTC）
    KEY idx_bookings_user_status (user_id, status),  -- 索引：按用户 + 状态查询
    KEY idx_bookings_status_slot (status, slot_time) -- 索引：对账扫描过期/爽约预约
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;

-- 表：idempotency_records（幂等记录：MCP 工具调用的幂等键与响应缓存）
CREATE TABLE IF NOT EXISTS idempotency_records (
    scope         VARCHAR(64) NOT NULL,   -- 幂等作用域（如 create_commitment / update_booking_status）
    idem_key      VARCHAR(128) NOT NULL,  -- 幂等键（调用方传入的 idempotencyKey）
    request_hash  VARCHAR(64) NOT NULL,   -- 请求参数规范哈希（同键异参判冲突）
    response_json MEDIUMTEXT NOT NULL,    -- 首次调用的响应 JSON（幂等重放时返回）
    created_at    DATETIME(6) NOT NULL,   -- 创建时间（UTC）
    PRIMARY KEY (scope, idem_key)         -- 联合主键：幂等作用域 + 幂等键
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;

-- 表：outbox_events（Outbox 事件：业务变更同事务落库、异步投递 RabbitMQ）
CREATE TABLE IF NOT EXISTS outbox_events (
    id             VARCHAR(64) NOT NULL PRIMARY KEY,  -- 事件 ID（主键，evt_ 前缀）
    aggregate_type VARCHAR(64) NOT NULL,              -- 聚合类型（commitment / booking）
    aggregate_id   VARCHAR(64) NOT NULL,              -- 聚合 ID（对应承诺/预约 ID）
    event_type     VARCHAR(128) NOT NULL,             -- 事件类型（如 commitment.created / booking.status_changed，兼作路由键）
    payload_json   MEDIUMTEXT NOT NULL,               -- 事件负载 JSON（含事件信封：eventId/eventType/occurredAt/payload 等）
    status         VARCHAR(16) NOT NULL DEFAULT 'PENDING', -- 投递状态：PENDING=待投递 | PUBLISHED=已投递 | DEAD=死信
    attempts       INT NOT NULL DEFAULT 0,            -- 已尝试投递次数
    last_error     VARCHAR(500) NULL,                 -- 最近一次投递失败原因
    created_at     DATETIME(6) NOT NULL,              -- 创建时间（UTC）
    next_retry_at  DATETIME(6) NOT NULL,              -- 下次重试时间（UTC，失败指数退避）
    published_at   DATETIME(6) NULL,                  -- 投递完成时间（UTC）
    KEY idx_outbox_status_retry (status, next_retry_at), -- 索引：扫描到期待投递事件
    KEY idx_outbox_aggregate (aggregate_type, aggregate_id) -- 索引：按聚合追溯事件
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;

-- 表：reconciliation_runs（对账执行记录：定时/手动对账的报告留档）
CREATE TABLE IF NOT EXISTS reconciliation_runs (
    id             VARCHAR(64) NOT NULL PRIMARY KEY, -- 对账记录 ID（主键，rec_ 前缀）
    trigger_source VARCHAR(32) NOT NULL,             -- 触发来源（scheduler=定时任务 | mcp_tool=工具调用）
    report_json    MEDIUMTEXT NOT NULL,              -- 对账报告 JSON（过期处理数、Outbox 投递统计、各状态计数等）
    created_at     DATETIME(6) NOT NULL              -- 创建时间（UTC）
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;
