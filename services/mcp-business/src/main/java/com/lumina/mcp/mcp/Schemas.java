package com.lumina.mcp.mcp;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

public final class Schemas {

    private Schemas() {
    }

    public static Map<String, Object> object(List<String> required, Map<String, Object> properties) {
        Map<String, Object> schema = new LinkedHashMap<>();
        schema.put("type", "object");
        schema.put("properties", properties);
        schema.put("required", required);
        schema.put("additionalProperties", false);
        return schema;
    }

    public static Map<String, Object> string(String description) {
        Map<String, Object> property = new LinkedHashMap<>();
        property.put("type", "string");
        property.put("description", description);
        return property;
    }

    public static Map<String, Object> enumString(String description, List<String> values) {
        Map<String, Object> property = string(description);
        property.put("enum", values);
        return property;
    }

    public static Map<String, Object> integer(String description, int min, int max, int defaultValue) {
        Map<String, Object> property = new LinkedHashMap<>();
        property.put("type", "integer");
        property.put("description", description);
        property.put("minimum", min);
        property.put("maximum", max);
        property.put("default", defaultValue);
        return property;
    }
}
