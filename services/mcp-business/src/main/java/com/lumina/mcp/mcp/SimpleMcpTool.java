package com.lumina.mcp.mcp;

import java.util.Map;
import java.util.function.Function;

public record SimpleMcpTool(
        String name,
        String description,
        Map<String, Object> inputSchema,
        Function<Map<String, Object>, Map<String, Object>> handler) implements McpTool {

    @Override
    public Map<String, Object> invoke(Map<String, Object> arguments) {
        return handler.apply(arguments == null ? Map.of() : arguments);
    }
}
