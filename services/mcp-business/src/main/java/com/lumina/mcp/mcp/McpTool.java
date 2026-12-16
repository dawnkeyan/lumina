package com.lumina.mcp.mcp;

import java.util.Map;

/**
 * MCP 工具协议：名称 + 描述 + JSON Schema + 执行函数。
 */
public interface McpTool {

    String name();

    String description();

    Map<String, Object> inputSchema();

    Map<String, Object> invoke(Map<String, Object> arguments);
}
