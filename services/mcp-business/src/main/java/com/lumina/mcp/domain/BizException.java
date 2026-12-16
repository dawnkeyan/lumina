package com.lumina.mcp.domain;

/**
 * 业务异常：会被 MCP tools/call 包装成 isError=true 的工具结果。
 */
public class BizException extends RuntimeException {

    private final String code;

    public BizException(String code, String message) {
        super(message);
        this.code = code;
    }

    public String getCode() {
        return code;
    }
}
