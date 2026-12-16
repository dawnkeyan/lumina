package com.lumina.mcp.util;

import java.util.Map;

import com.lumina.mcp.domain.BizException;

public final class Args {

    private Args() {
    }

    public static String requireString(Map<String, Object> args, String key) {
        String value = optionalString(args, key);
        if (value == null) {
            throw new BizException("VALIDATION_ERROR", "缺少必填参数：" + key);
        }
        return value;
    }

    public static String optionalString(Map<String, Object> args, String key) {
        if (args == null) {
            return null;
        }
        Object raw = args.get(key);
        if (raw == null) {
            return null;
        }
        String text = String.valueOf(raw).trim();
        return text.isEmpty() ? null : text;
    }

    public static Integer optionalInt(Map<String, Object> args, String key, int defaultValue, int min, int max) {
        if (args == null || args.get(key) == null) {
            return defaultValue;
        }
        Object raw = args.get(key);
        int value;
        if (raw instanceof Number number) {
            value = number.intValue();
        } else {
            try {
                value = Integer.parseInt(String.valueOf(raw).trim());
            } catch (NumberFormatException ex) {
                throw new BizException("VALIDATION_ERROR", "参数 " + key + " 必须为整数");
            }
        }
        if (value < min || value > max) {
            throw new BizException("VALIDATION_ERROR", "参数 " + key + " 超出范围 [" + min + ", " + max + "]");
        }
        return value;
    }
}
