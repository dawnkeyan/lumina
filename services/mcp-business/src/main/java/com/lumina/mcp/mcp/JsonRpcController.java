package com.lumina.mcp.mcp;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

import com.lumina.mcp.domain.BizException;

/**
 * MCP Streamable HTTP 传输：POST /mcp 处理 JSON-RPC 2.0 请求（initialize / tools/list / tools/call）。
 */
@RestController
public class JsonRpcController {

    private static final Logger log = LoggerFactory.getLogger(JsonRpcController.class);
    private static final String DEFAULT_PROTOCOL_VERSION = "2025-03-26";

    private final McpToolRegistry registry;
    private final String serverName;
    private final String serverVersion;

    public JsonRpcController(
            McpToolRegistry registry,
            @Value("${lumina.mcp.server-name:lumina-mcp-business}") String serverName,
            @Value("${lumina.mcp.server-version:1.0.0}") String serverVersion) {
        this.registry = registry;
        this.serverName = serverName;
        this.serverVersion = serverVersion;
    }

    @GetMapping("/healthz")
    public Map<String, Object> healthz() {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("status", "ok");
        body.put("service", serverName);
        body.put("tools", registry.size());
        return body;
    }

    @PostMapping("/mcp")
    public ResponseEntity<Map<String, Object>> handle(@RequestBody Map<String, Object> body) {
        Object id = body.get("id");
        boolean notification = !body.containsKey("id") || id == null;
        if (notification) {
            // notifications/initialized 等通知无需 JSON-RPC 响应
            return ResponseEntity.status(HttpStatus.ACCEPTED).build();
        }
        String method = body.get("method") == null ? "" : String.valueOf(body.get("method"));
        try {
            Object result = switch (method) {
                case "initialize" -> initializeResult(body);
                case "ping" -> Map.of();
                case "tools/list" -> Map.of("tools", registry.definitions());
                case "tools/call" -> callTool(body);
                case "resources/list" -> Map.of("resources", List.of());
                case "prompts/list" -> Map.of("prompts", List.of());
                default -> throw new McpProtocolException(-32601, "Method not found: " + method);
            };
            Map<String, Object> response = new LinkedHashMap<>();
            response.put("jsonrpc", "2.0");
            response.put("id", id);
            response.put("result", result);
            return ResponseEntity.ok(response);
        } catch (McpProtocolException ex) {
            return ResponseEntity.ok(errorResponse(id, ex.getCode(), ex.getMessage(), null));
        } catch (BizException ex) {
            Map<String, Object> data = new LinkedHashMap<>();
            data.put("code", ex.getCode());
            return ResponseEntity.ok(errorResponse(id, -32602, ex.getMessage(), data));
        } catch (Exception ex) {
            log.error("jsonrpc_internal_error method={}", method, ex);
            return ResponseEntity.ok(errorResponse(id, -32603, "Internal error: " + ex.getMessage(), null));
        }
    }

    @ExceptionHandler(HttpMessageNotReadableException.class)
    public ResponseEntity<Map<String, Object>> handleUnreadable(HttpMessageNotReadableException ex) {
        return ResponseEntity.ok(errorResponse(null, -32700, "Parse error", null));
    }

    private Map<String, Object> initializeResult(Map<String, Object> body) {
        Map<String, Object> params = asMap(body.get("params"));
        Object requested = params.get("protocolVersion");
        String protocolVersion = requested == null ? DEFAULT_PROTOCOL_VERSION : String.valueOf(requested);
        Map<String, Object> toolsCapability = new LinkedHashMap<>();
        toolsCapability.put("listChanged", false);
        Map<String, Object> capabilities = new LinkedHashMap<>();
        capabilities.put("tools", toolsCapability);
        Map<String, Object> serverInfo = new LinkedHashMap<>();
        serverInfo.put("name", serverName);
        serverInfo.put("version", serverVersion);
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("protocolVersion", protocolVersion);
        result.put("capabilities", capabilities);
        result.put("serverInfo", serverInfo);
        result.put(
                "instructions",
                "Lumina 情绪教练业务工具：微行动承诺、咨询预约、对账与业务概览。所有写操作支持 idempotencyKey。");
        return result;
    }

    private Map<String, Object> callTool(Map<String, Object> body) {
        Map<String, Object> params = asMap(body.get("params"));
        Object nameRaw = params.get("name");
        String name = nameRaw == null ? "" : String.valueOf(nameRaw);
        if (name.isBlank()) {
            throw new McpProtocolException(-32602, "tools/call 缺少 params.name");
        }
        Map<String, Object> arguments = asMap(params.get("arguments"));
        return registry.callTool(name, arguments);
    }

    private static Map<String, Object> asMap(Object value) {
        if (value instanceof Map<?, ?> map) {
            Map<String, Object> result = new LinkedHashMap<>();
            map.forEach((key, val) -> result.put(String.valueOf(key), val));
            return result;
        }
        return new LinkedHashMap<>();
    }

    private static Map<String, Object> errorResponse(
            Object id, int code, String message, Map<String, Object> data) {
        Map<String, Object> error = new LinkedHashMap<>();
        error.put("code", code);
        error.put("message", message);
        if (data != null) {
            error.put("data", data);
        }
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("jsonrpc", "2.0");
        response.put("id", id);
        response.put("error", error);
        return response;
    }
}
