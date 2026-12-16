package com.lumina.mcp.service;

import java.time.Duration;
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
import com.lumina.mcp.domain.BookingStatus;
import com.lumina.mcp.util.Args;
import com.lumina.mcp.util.Hashing;
import com.lumina.mcp.util.Times;

/**
 * 咨询/倾诉预约业务：状态机 + 乐观锁 + 幂等 + Outbox，对账时处理过期/爽约。
 */
@Service
public class BookingService {

    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final IdempotencyService idempotency;
    private final OutboxService outbox;

    private static final Duration NO_SHOW_GRACE = Duration.ofHours(2);

    private static final RowMapper<Booking> ROW_MAPPER = (rs, rowNum) -> new Booking(
            rs.getString("id"),
            rs.getString("user_id"),
            rs.getString("session_id"),
            rs.getString("turn_id"),
            rs.getString("counselor_id"),
            Times.instant(rs.getTimestamp("slot_time")),
            rs.getString("topic"),
            BookingStatus.valueOf(rs.getString("status")),
            rs.getString("reason"),
            rs.getInt("version"),
            Times.instant(rs.getTimestamp("created_at")),
            Times.instant(rs.getTimestamp("updated_at")));

    public BookingService(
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
        String counselorId = Args.requireString(args, "counselorId");
        String slotRaw = Args.requireString(args, "slotTime");
        Instant slotTime = Times.parseIso(slotRaw);
        if (slotTime == null) {
            throw new BizException("VALIDATION_ERROR", "slotTime 不能为空");
        }
        String topic = Args.optionalString(args, "topic");
        String sessionId = Args.optionalString(args, "sessionId");
        String turnId = Args.optionalString(args, "turnId");
        String idemKey = Args.optionalString(args, "idempotencyKey");
        String hash = Hashing.canonicalHash(mapper, args);

        if (idemKey != null) {
            Optional<Map<String, Object>> replay = idempotency.findReplay("create_booking", idemKey, hash);
            if (replay.isPresent()) {
                return replay.get();
            }
        }
        Instant now = Instant.now();
        if (slotTime.isBefore(now)) {
            throw new BizException("VALIDATION_ERROR", "slotTime 不能早于当前时间");
        }
        String id = "bk_" + UUID.randomUUID().toString().replace("-", "");
        jdbc.update(
                "INSERT INTO consult_bookings(id, user_id, session_id, turn_id, counselor_id, slot_time, "
                        + "topic, status, version, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                id,
                userId,
                sessionId,
                turnId,
                counselorId,
                Times.ts(slotTime),
                topic,
                BookingStatus.PENDING.name(),
                Times.ts(now),
                Times.ts(now));

        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("bookingId", id);
        payload.put("userId", userId);
        payload.put("counselorId", counselorId);
        payload.put("slotTime", Times.iso(slotTime));
        payload.put("topic", topic);
        payload.put("status", BookingStatus.PENDING.name());
        outbox.enqueue("booking", id, "booking.created", payload);

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("booking", requireById(id).toMap());
        result.put("idempotentReplay", false);
        idempotency.save("create_booking", idemKey, hash, result);
        return result;
    }

    @Transactional
    public Map<String, Object> updateStatus(Map<String, Object> args) {
        String id = Args.requireString(args, "bookingId");
        BookingStatus target = BookingStatus.parse(Args.requireString(args, "targetStatus"));
        String reason = Args.optionalString(args, "reason");
        String idemKey = Args.optionalString(args, "idempotencyKey");
        String hash = Hashing.canonicalHash(mapper, args);

        if (idemKey != null) {
            Optional<Map<String, Object>> replay = idempotency.findReplay(
                    "update_booking_status", idemKey, hash);
            if (replay.isPresent()) {
                return replay.get();
            }
        }
        Booking current = requireById(id);
        boolean changed = false;
        if (current.status() != target) {
            current.status().assertTransitionTo(target);
            applyTransition(current, target, reason, "mcp");
            changed = true;
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("booking", requireById(id).toMap());
        result.put("changed", changed);
        result.put("idempotentReplay", false);
        idempotency.save("update_booking_status", idemKey, hash, result);
        return result;
    }

    public Map<String, Object> get(Map<String, Object> args) {
        String id = Args.requireString(args, "bookingId");
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("booking", requireById(id).toMap());
        return result;
    }

    public Map<String, Object> list(Map<String, Object> args) {
        String userId = Args.requireString(args, "userId");
        String statusRaw = Args.optionalString(args, "status");
        int limit = Args.optionalInt(args, "limit", 20, 1, 100);
        List<Booking> rows;
        if (statusRaw != null) {
            BookingStatus status = BookingStatus.parse(statusRaw);
            rows = jdbc.query(
                    "SELECT * FROM consult_bookings WHERE user_id = ? AND status = ? "
                            + "ORDER BY slot_time DESC LIMIT ?",
                    ROW_MAPPER,
                    userId,
                    status.name(),
                    limit);
        } else {
            rows = jdbc.query(
                    "SELECT * FROM consult_bookings WHERE user_id = ? ORDER BY slot_time DESC LIMIT ?",
                    ROW_MAPPER,
                    userId,
                    limit);
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("items", rows.stream().map(Booking::toMap).toList());
        result.put("total", rows.size());
        return result;
    }

    public Map<String, Object> statusCounts() {
        Map<String, Object> counts = new LinkedHashMap<>();
        for (BookingStatus status : BookingStatus.values()) {
            counts.put(status.name().toLowerCase(), 0L);
        }
        for (Map<String, Object> row : jdbc.queryForList(
                "SELECT status, COUNT(*) AS cnt FROM consult_bookings GROUP BY status")) {
            counts.put(String.valueOf(row.get("status")).toLowerCase(),
                    ((Number) row.get("cnt")).longValue());
        }
        return counts;
    }

    public List<String> findOverdueIds(Instant now, int limit) {
        Instant noShowCutoff = now.minus(NO_SHOW_GRACE);
        return jdbc.query(
                "SELECT id FROM consult_bookings WHERE (status = 'PENDING' AND slot_time < ?) "
                        + "OR (status = 'CONFIRMED' AND slot_time < ?) ORDER BY slot_time ASC LIMIT ?",
                (rs, rowNum) -> rs.getString(1),
                Times.ts(now),
                Times.ts(noShowCutoff),
                limit);
    }

    @Transactional
    public String reconcileOverdue(String id, Instant now) {
        Booking current = findById(id);
        if (current == null || current.status().isTerminal()) {
            return null;
        }
        if (current.status() == BookingStatus.PENDING && current.slotTime().isBefore(now)) {
            current.status().assertTransitionTo(BookingStatus.EXPIRED);
            applyTransition(current, BookingStatus.EXPIRED, "slot_passed_unconfirmed", "reconcile");
            return BookingStatus.EXPIRED.name();
        }
        if (current.status() == BookingStatus.CONFIRMED
                && current.slotTime().isBefore(now.minus(NO_SHOW_GRACE))) {
            current.status().assertTransitionTo(BookingStatus.NO_SHOW);
            applyTransition(current, BookingStatus.NO_SHOW, "slot_passed_no_show", "reconcile");
            return BookingStatus.NO_SHOW.name();
        }
        return null;
    }

    private void applyTransition(Booking current, BookingStatus target, String reason, String source) {
        Instant now = Instant.now();
        int updated = jdbc.update(
                "UPDATE consult_bookings SET status = ?, reason = ?, version = version + 1, updated_at = ? "
                        + "WHERE id = ? AND version = ?",
                target.name(),
                reason,
                Times.ts(now),
                current.id(),
                current.version());
        if (updated == 0) {
            throw new BizException("CONCURRENT_MODIFICATION", "预约状态已被并发修改，请重试");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("bookingId", current.id());
        payload.put("userId", current.userId());
        payload.put("from", current.status().name());
        payload.put("to", target.name());
        payload.put("reason", reason == null ? "" : reason);
        payload.put("source", source);
        outbox.enqueue("booking", current.id(), "booking.status_changed", payload);
    }

    private Booking findById(String id) {
        List<Booking> rows = jdbc.query("SELECT * FROM consult_bookings WHERE id = ?", ROW_MAPPER, id);
        return rows.isEmpty() ? null : rows.get(0);
    }

    private Booking requireById(String id) {
        Booking booking = findById(id);
        if (booking == null) {
            throw new BizException("NOT_FOUND", "预约不存在：" + id);
        }
        return booking;
    }

    public record Booking(
            String id,
            String userId,
            String sessionId,
            String turnId,
            String counselorId,
            Instant slotTime,
            String topic,
            BookingStatus status,
            String reason,
            int version,
            Instant createdAt,
            Instant updatedAt) {

        public Map<String, Object> toMap() {
            Map<String, Object> map = new LinkedHashMap<>();
            map.put("id", id);
            map.put("userId", userId);
            map.put("sessionId", sessionId);
            map.put("turnId", turnId);
            map.put("counselorId", counselorId);
            map.put("slotTime", Times.iso(slotTime));
            map.put("topic", topic);
            map.put("status", status.name());
            map.put("reason", reason);
            map.put("version", version);
            map.put("createdAt", Times.iso(createdAt));
            map.put("updatedAt", Times.iso(updatedAt));
            return map;
        }
    }
}
