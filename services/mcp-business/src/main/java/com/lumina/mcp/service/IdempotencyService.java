package com.lumina.mcp.service;

import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.lumina.mcp.domain.BizException;
import com.lumina.mcp.util.Times;

/**
 * 幂等记录：同一 scope + key 且请求摘要一致时回放上次结果，不一致则报冲突。
 */
@Service
public class IdempotencyService {

    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;

    public IdempotencyService(JdbcTemplate jdbc, ObjectMapper mapper) {
        this.jdbc = jdbc;
        this.mapper = mapper;
    }

    public Optional<Map<String, Object>> findReplay(String scope, String key, String requestHash) {
        if (key == null || key.isBlank()) {
            return Optional.empty();
        }
        List<StoredRecord> rows = jdbc.query(
                "SELECT request_hash, response_json FROM idempotency_records WHERE scope = ? AND idem_key = ?",
                (rs, rowNum) -> new StoredRecord(rs.getString(1), rs.getString(2)),
                scope,
                key);
        if (rows.isEmpty()) {
            return Optional.empty();
        }
        StoredRecord row = rows.get(0);
        if (!requestHash.equals(row.requestHash())) {
            throw new BizException("IDEMPOTENCY_CONFLICT", "相同幂等键对应了不同的请求参数");
        }
        try {
            Map<String, Object> replay = mapper.readValue(
                    row.responseJson(), new TypeReference<LinkedHashMap<String, Object>>() {
                    });
            replay.put("idempotentReplay", true);
            return Optional.of(replay);
        } catch (JsonProcessingException ex) {
            throw new BizException("IDEMPOTENCY_CORRUPT", "幂等响应记录损坏");
        }
    }

    public void save(String scope, String key, String requestHash, Map<String, Object> response) {
        if (key == null || key.isBlank()) {
            return;
        }
        try {
            String json = mapper.writeValueAsString(response);
            jdbc.update(
                    "INSERT INTO idempotency_records(scope, idem_key, request_hash, response_json, created_at) "
                            + "VALUES (?, ?, ?, ?, ?)",
                    scope,
                    key,
                    requestHash,
                    json,
                    Times.ts(Instant.now()));
        } catch (JsonProcessingException ex) {
            throw new BizException("SERIALIZATION_ERROR", "幂等响应序列化失败");
        }
    }

    private record StoredRecord(String requestHash, String responseJson) {
    }
}
