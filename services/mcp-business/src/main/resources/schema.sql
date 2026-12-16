-- Lumina MCP 业务服务表结构（MySQL 8，幂等建表）

CREATE TABLE IF NOT EXISTS commitments (
    id VARCHAR(64) NOT NULL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    session_id VARCHAR(64) NULL,
    turn_id VARCHAR(64) NULL,
    title VARCHAR(200) NOT NULL,
    action_text VARCHAR(1000) NOT NULL,
    due_at DATETIME(6) NULL,
    status VARCHAR(24) NOT NULL,
    version INT NOT NULL DEFAULT 0,
    created_at DATETIME(6) NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    KEY idx_commitments_user_status (user_id, status),
    KEY idx_commitments_status_due (status, due_at)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;

CREATE TABLE IF NOT EXISTS consult_bookings (
    id VARCHAR(64) NOT NULL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    session_id VARCHAR(64) NULL,
    turn_id VARCHAR(64) NULL,
    counselor_id VARCHAR(64) NOT NULL,
    slot_time DATETIME(6) NOT NULL,
    topic VARCHAR(500) NULL,
    status VARCHAR(24) NOT NULL,
    reason VARCHAR(500) NULL,
    version INT NOT NULL DEFAULT 0,
    created_at DATETIME(6) NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    KEY idx_bookings_user_status (user_id, status),
    KEY idx_bookings_status_slot (status, slot_time)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;

CREATE TABLE IF NOT EXISTS idempotency_records (
    scope VARCHAR(64) NOT NULL,
    idem_key VARCHAR(128) NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    response_json MEDIUMTEXT NOT NULL,
    created_at DATETIME(6) NOT NULL,
    PRIMARY KEY (scope, idem_key)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;

CREATE TABLE IF NOT EXISTS outbox_events (
    id VARCHAR(64) NOT NULL PRIMARY KEY,
    aggregate_type VARCHAR(64) NOT NULL,
    aggregate_id VARCHAR(64) NOT NULL,
    event_type VARCHAR(128) NOT NULL,
    payload_json MEDIUMTEXT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
    attempts INT NOT NULL DEFAULT 0,
    last_error VARCHAR(500) NULL,
    created_at DATETIME(6) NOT NULL,
    next_retry_at DATETIME(6) NOT NULL,
    published_at DATETIME(6) NULL,
    KEY idx_outbox_status_retry (status, next_retry_at),
    KEY idx_outbox_aggregate (aggregate_type, aggregate_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;

CREATE TABLE IF NOT EXISTS reconciliation_runs (
    id VARCHAR(64) NOT NULL PRIMARY KEY,
    trigger_source VARCHAR(32) NOT NULL,
    report_json MEDIUMTEXT NOT NULL,
    created_at DATETIME(6) NOT NULL
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;
