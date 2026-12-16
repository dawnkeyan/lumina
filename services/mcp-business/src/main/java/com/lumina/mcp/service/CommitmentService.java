package com.lumina.mcp.service;

import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.lumina.mcp.domain.BizException;
import com.lumina.mcp.domain.CommitmentStatus;
import com.lumina.mcp.util.Args;
import com.lumina.mcp.util.Hashing;
import com.lumina.mcp.util.Times;

/**
 * 微行动承诺业务：状态机流转 + 乐观锁 + 幂等 + Outbox 事件。
 */
@Service
public class CommitmentService {

    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final IdempotencyService idempotency;
    private final OutboxService outbox;

    private static final RowMapper<Commitment> ROW_MAPPER = (rs, rowNum) -> new Commitment(
            rs.getString("id"),
            rs.getString("user_id"),
            rs.getString("session_id"),
            rs.getString("turn_id"),
            rs.getString("title"),
            rs.getString("action_text"),
            Times.instant(rs.getTimestamp("due_at")),
            CommitmentStatus.valueOf(rs.getString("status")),
            rs.getInt("version"),
            Times.instant(rs.getTimestamp("created_at")),
            Times.instant(rs.getTimestamp("updated_at")));

    public CommitmentService(
            JdbcTemplate jdbc,
            ObjectMapper mapper,
            IdempotencyService idempotency,
            OutboxService outbox) {
        this.jdbc = jdbc;
        this.mapper = mapper;
        this.idempotency = idempotency;
        this.outbox = outbox;
    }

    @Transactional
    public Map<String, Object> create(Map<String, Object> args) {
        String userId = Args.requireString(args, "userId");
        String title = Args.requireString(args, "title");
        String actionText = Args.requireString(args, "actionText");
        if (title.length() > 200) {
            throw new BizException("VALIDATION_ERROR", "title 长度不能超过 200");
        }
        if (actionText.length() > 1000) {
            throw new BizException("VALIDATION_ERROR", "actionText 长度不能超过 1000");
        }
        String sessionId = Args.optionalString(args, "sessionId");
        String turnId = Args.optionalString(args, "turnId");
        Instant dueAt = Times.parseIso(args.get("dueAt"));
        String idemKey = Args.optionalString(args, "idempotencyKey");
        String hash = Hashing.canonicalHash(mapper, args);

        if (idemKey != null) {
            Optional<Map<String, Object>> replay = idempotency.findReplay("create_commitment", idemKey, hash);
            if (replay.isPresent()) {
                return replay.get();
            }
        }
        Instant now = Instant.now();
        if (dueAt != null && dueAt.isBefore(now)) {
            throw new BizException("VALIDATION_ERROR", "dueAt 不能早于当前时间");
        }
        String id = "cm_" + UUID.randomUUID().toString().replace("-", "");
        CommitmentStatus status = dueAt != null ? CommitmentStatus.SCHEDULED : CommitmentStatus.CREATED;
        jdbc.update(
                "INSERT INTO commitments(id, user_id, session_id, turn_id, title, action_text, due_at, "
                        + "status, version, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                id,
                userId,
                sessionId,
                turnId,
                title,
                actionText,
                Times.ts(dueAt),
                status.name(),
                Times.ts(now),
                Times.ts(now));

        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("commitmentId", id);
        payload.put("userId", userId);
        payload.put("title", title);
        payload.put("actionText", actionText);
        payload.put("dueAt", Times.iso(dueAt));
        payload.put("status", status.name());
        outbox.enqueue("commitment", id, "commitment.created", payload);

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("commitment", requireById(id).toMap());
        result.put("idempotentReplay", false);
        idempotency.save("create_commitment", idemKey, hash, result);
        return result;
    }

    @Transactional
    public Map<String, Object> updateStatus(Map<String, Object> args) {
        String id = Args.requireString(args, "commitmentId");
        CommitmentStatus target = CommitmentStatus.parse(Args.requireString(args, "targetStatus"));
        String reason = Args.optionalString(args, "reason");
        String idemKey = Args.optionalString(args, "idempotencyKey");
        String hash = Hashing.canonicalHash(mapper, args);

        if (idemKey != null) {
            Optional<Map<String, Object>> replay = idempotency.findReplay(
                    "update_commitment_status", idemKey, hash);
            if (replay.isPresent()) {
                return replay.get();
            }
        }
        Commitment current = requireById(id);
        boolean changed = false;
        if (current.status() != target) {
            current.status().assertTransitionTo(target);
            applyTransition(current, target, reason, "mcp");
            changed = true;
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("commitment", requireById(id).toMap());
        result.put("changed", changed);
        result.put("idempotentReplay", false);
        idempotency.save("update_commitment_status", idemKey, hash, result);
        return result;
    }

    public Map<String, Object> get(Map<String, Object> args) {
        String id = Args.requireString(args, "commitmentId");
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("commitment", requireById(id).toMap());
        return result;
    }

    public Map<String, Object> list(Map<String, Object> args) {
        String userId = Args.requireString(args, "userId");
        String statusRaw = Args.optionalString(args, "status");
        int limit = Args.optionalInt(args, "limit", 20, 1, 100);
        List<Commitment> rows;
        if (statusRaw != null) {
            CommitmentStatus status = CommitmentStatus.parse(statusRaw);
            rows = jdbc.query(
                    "SELECT * FROM commitments WHERE user_id = ? AND status = ? "
                            + "ORDER BY created_at DESC LIMIT ?",
                    ROW_MAPPER,
                    userId,
                    status.name(),
                    limit);
        } else {
            rows = jdbc.query(
                    "SELECT * FROM commitments WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                    ROW_MAPPER,
                    userId,
                    limit);
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("items", rows.stream().map(Commitment::toMap).toList());
        result.put("total", rows.size());
        return result;
    }

    public Map<String, Object> statusCounts() {
        Map<String, Object> counts = new LinkedHashMap<>();
        for (CommitmentStatus status : CommitmentStatus.values()) {
            counts.put(status.name().toLowerCase(), 0L);
        }
        for (Map<String, Object> row : jdbc.queryForList(
                "SELECT status, COUNT(*) AS cnt FROM commitments GROUP BY status")) {
            counts.put(String.valueOf(row.get("status")).toLowerCase(),
                    ((Number) row.get("cnt")).longValue());
        }
        return counts;
    }

    public List<String> findOverdueIds(Instant now, int limit) {
        return jdbc.query(
                "SELECT id FROM commitments WHERE status IN ('CREATED', 'SCHEDULED', 'IN_PROGRESS') "
                        + "AND due_at IS NOT NULL AND due_at < ? ORDER BY due_at ASC LIMIT ?",
                (rs, rowNum) -> rs.getString(1),
                Times.ts(now),
                limit);
    }

    @Transactional
    public boolean expireOverdue(String id, Instant now) {
        Commitment current = findById(id);
        if (current == null
                || current.status().isTerminal()
                || current.dueAt() == null
                || !current.dueAt().isBefore(now)) {
            return false;
        }
        current.status().assertTransitionTo(CommitmentStatus.EXPIRED);
        applyTransition(current, CommitmentStatus.EXPIRED, "due_at_passed", "reconcile");
        return true;
    }

    private void applyTransition(Commitment current, CommitmentStatus target, String reason, String source) {
        Instant now = Instant.now();
        int updated = jdbc.update(
                "UPDATE commitments SET status = ?, version = version + 1, updated_at = ? "
                        + "WHERE id = ? AND version = ?",
                target.name(),
                Times.ts(now),
                current.id(),
                current.version());
        if (updated == 0) {
            throw new BizException("CONCURRENT_MODIFICATION", "承诺状态已被并发修改，请重试");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("commitmentId", current.id());
        payload.put("userId", current.userId());
        payload.put("from", current.status().name());
        payload.put("to", target.name());
        payload.put("reason", reason == null ? "" : reason);
        payload.put("source", source);
        outbox.enqueue("commitment", current.id(), "commitment.status_changed", payload);
    }

    private Commitment findById(String id) {
        List<Commitment> rows = jdbc.query("SELECT * FROM commitments WHERE id = ?", ROW_MAPPER, id);
        return rows.isEmpty() ? null : rows.get(0);
    }

    private Commitment requireById(String id) {
        Commitment commitment = findById(id);
        if (commitment == null) {
            throw new BizException("NOT_FOUND", "承诺不存在：" + id);
        }
        return commitment;
    }

    public record Commitment(
            String id,
            String userId,
            String sessionId,
            String turnId,
            String title,
            String actionText,
            Instant dueAt,
            CommitmentStatus status,
            int version,
            Instant createdAt,
            Instant updatedAt) {

        public Map<String, Object> toMap() {
            Map<String, Object> map = new LinkedHashMap<>();
            map.put("id", id);
            map.put("userId", userId);
            map.put("sessionId", sessionId);
            map.put("turnId", turnId);
            map.put("title", title);
            map.put("actionText", actionText);
            map.put("dueAt", Times.iso(dueAt));
            map.put("status", status.name());
            map.put("version", version);
            map.put("createdAt", Times.iso(createdAt));
            map.put("updatedAt", Times.iso(updatedAt));
            return map;
        }
    }
}
