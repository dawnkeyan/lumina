package com.lumina.mcp.mcp;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.lumina.mcp.domain.BizException;

/**
 * 工具注册表：把 Spring 中的 McpTool Bean 暴露为 MCP tools/list 与 tools/call。
 */
@Component
public class McpToolRegistry {

    private static final Logger log = LoggerFactory.getLogger(McpToolRegistry.class);

    private final Map<String, McpTool> tools = new LinkedHashMap<>();
    private final ObjectMapper mapper;

    public McpToolRegistry(List<McpTool> toolList, ObjectMapper mapper) {
        this.mapper = mapper;
        for (McpTool tool : toolList) {
            tools.put(tool.name(), tool);
        }
    }

    public List<Map<String, Object>> definitions() {
        return tools.values().stream().map(tool -> {
            Map<String, Object> definition = new LinkedHashMap<>();
            definition.put("name", tool.name());
            definition.put("description", tool.description());
            definition.put("inputSchema", tool.inputSchema());
            return definition;
        }).toList();
    }

    public Map<String, Object> callTool(String name, Map<String, Object> arguments) {
        McpTool tool = tools.get(name);
        if (tool == null) {
            throw new McpProtocolException(-32602, "Unknown tool: " + name);
        }
        try {
            Map<String, Object> structured = tool.invoke(arguments == null ? Map.of() : arguments);
            return toolResult(structured, false, null);
        } catch (BizException ex) {
            Map<String, Object> error = new LinkedHashMap<>();
            error.put("code", ex.getCode());
            error.put("message", ex.getMessage());
            return toolResult(Map.of("error", error), true, ex.getCode() + ": " + ex.getMessage());
        } catch (Exception ex) {
            log.error("tool_invoke_failed tool={}", name, ex);
            Map<String, Object> error = new LinkedHashMap<>();
            error.put("code", "INTERNAL_ERROR");
            error.put("message", ex.getMessage() == null ? ex.getClass().getSimpleName() : ex.getMessage());
            return toolResult(Map.of("error", error), true, "INTERNAL_ERROR: " + error.get("message"));
        }
    }

    private Map<String, Object> toolResult(Map<String, Object> structured, boolean isError, String text) {
        String contentText = text;
        if (contentText == null) {
            try {
                contentText = mapper.writeValueAsString(structured);
            } catch (Exception ex) {
                contentText = String.valueOf(structured);
            }
            if (contentText.length() > 2000) {
                contentText = contentText.substring(0, 2000) + "...(truncated)";
            }
        }
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("content", List.of(Map.of("type", "text", "text", contentText)));
        response.put("structuredContent", structured);
        response.put("isError", isError);
        return response;
    }

    public int size() {
        return tools.size();
    }
}
