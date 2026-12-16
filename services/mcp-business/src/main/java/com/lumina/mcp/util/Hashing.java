package com.lumina.mcp.util;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;

public final class Hashing {

    private Hashing() {
    }

    /**
     * 对参数做键排序后的规范化 JSON 摘要，用于幂等请求一致性校验。
     */
    public static String canonicalHash(ObjectMapper mapper, Object value) {
        try {
            ObjectMapper sorted = mapper.copy()
                    .configure(SerializationFeature.ORDER_MAP_ENTRIES_BY_KEYS, true);
            String json = sorted.writeValueAsString(value);
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(digest.digest(json.getBytes(StandardCharsets.UTF_8)));
        } catch (JsonProcessingException | NoSuchAlgorithmException ex) {
            throw new IllegalStateException("canonical hash failed", ex);
        }
    }
}
