package com.lumina.mcp.service;

import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.lumina.mcp.domain.BizException;
import com.lumina.mcp.util.Times;

/**
 * Outbox 事务消息：业务变更与事件记录同库同事务写入，由发布器异步投递 RabbitMQ。
 */
@Service
public class OutboxService {

    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final int maxAttempts;

    public OutboxService(
            JdbcTemplate jdbc,
            ObjectMapper mapper,
            @Value("${lumina.outbox.max-attempts:5}") int maxAttempts) {
        this.jdbc = jdbc;
        this.mapper = mapper;
        this.maxAttempts = maxAttempts;
    }

    public void enqueue(String aggregateType, String aggregateId, String eventType, Map<String, Object> payload) {
        Instant now = Instant.now();
        String id = "evt_" + UUID.randomUUID().toString().replace("-", "");
        Map<String, Object> envelope = new LinkedHashMap<>();
        envelope.put("eventId", id);
        envelope.put("eventType", eventType);
        envelope.put("aggregateType", aggregateType);
        envelope.put("aggregateId", aggregateId);
        envelope.put("occurredAt", now.toString());
        envelope.put("payload", payload);
        try {
            String json = mapper.writeValueAsString(envelope);
            jdbc.update(
                    "INSERT INTO outbox_events(id, aggregate_type, aggregate_id, event_type, payload_json, "
                            + "status, attempts, created_at, next_retry_at) VALUES (?, ?, ?, ?, ?, 'PENDING', 0, ?, ?)",
                    id,
                    aggregateType,
                    aggregateId,
                    eventType,
                    json,
                    Times.ts(now),
                    Times.ts(now));
        } catch (JsonProcessingException ex) {
            throw new BizException("SERIALIZATION_ERROR", "Outbox 事件序列化失败");
        }
    }

    public List<OutboxEvent> findDue(int limit) {
        return jdbc.query(
                "SELECT id, event_type, payload_json, attempts FROM outbox_events "
                        + "WHERE status = 'PENDING' AND next_retry_at <= ? ORDER BY created_at ASC LIMIT ?",
                (rs, rowNum) -> new OutboxEvent(
                        rs.getString(1), rs.getString(2), rs.getString(3), rs.getInt(4)),
                Times.ts(Instant.now()),
                limit);
    }

    public void markPublished(String id) {
        jdbc.update(
                "UPDATE outbox_events SET status = 'PUBLISHED', published_at = ?, last_error = NULL WHERE id = ?",
                Times.ts(Instant.now()),
                id);
    }

    public void markFailed(String id, String error, int previousAttempts) {
        int attempts = previousAttempts + 1;
        String truncated = truncate(error, 480);
        if (attempts >= maxAttempts) {
            jdbc.update(
                    "UPDATE outbox_events SET status = 'DEAD', attempts = ?, last_error = ? WHERE id = ?",
                    attempts,
                    truncated,
                    id);
            return;
        }
        long delaySeconds = Math.min(60, (long) Math.pow(2, attempts));
        jdbc.update(
                "UPDATE outbox_events SET attempts = ?, last_error = ?, next_retry_at = ? WHERE id = ?",
                attempts,
                truncated,
                Times.ts(Instant.now().plusSeconds(delaySeconds)),
                id);
    }

    public Map<String, Object> stats() {
        Map<String, Object> counts = new LinkedHashMap<>();
        counts.put("pending", 0L);
        counts.put("published", 0L);
        counts.put("dead", 0L);
        for (Map<String, Object> row : jdbc.queryForList(
                "SELECT status, COUNT(*) AS cnt FROM outbox_events GROUP BY status")) {
            counts.put(String.valueOf(row.get("status")).toLowerCase(),
                    ((Number) row.get("cnt")).longValue());
        }
        return counts;
    }

    private static String truncate(String text, int max) {
        if (text == null) {
            return null;
        }
        return text.length() <= max ? text : text.substring(0, max);
    }

    public record OutboxEvent(String id, String eventType, String payloadJson, int attempts) {
    }
}
