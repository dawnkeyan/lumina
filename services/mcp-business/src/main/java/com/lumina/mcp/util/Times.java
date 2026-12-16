package com.lumina.mcp.util;

import java.sql.Timestamp;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeParseException;

import com.lumina.mcp.domain.BizException;

public final class Times {

    private Times() {
    }

    public static Timestamp ts(Instant instant) {
        return instant == null ? null : Timestamp.from(instant);
    }

    public static Instant instant(Timestamp ts) {
        return ts == null ? null : ts.toInstant();
    }

    public static String iso(Instant instant) {
        return instant == null ? null : instant.toString();
    }

    /**
     * 解析 ISO-8601 时间（支持带偏移的 OffsetDateTime 与无偏移的 LocalDateTime，后者按 UTC 处理）。
     */
    public static Instant parseIso(Object raw) {
        if (raw == null) {
            return null;
        }
        String text = String.valueOf(raw).trim();
        if (text.isEmpty()) {
            return null;
        }
        try {
            return OffsetDateTime.parse(text).toInstant();
        } catch (DateTimeParseException ignored) {
            // fallthrough
        }
        try {
            return LocalDateTime.parse(text).toInstant(ZoneOffset.UTC);
        } catch (DateTimeParseException ex) {
            throw new BizException("VALIDATION_ERROR", "时间格式不合法，需为 ISO-8601：" + text);
        }
    }
}
