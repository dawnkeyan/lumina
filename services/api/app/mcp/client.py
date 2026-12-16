"""Java 业务 MCP 服务客户端（JSON-RPC 2.0 over Streamable HTTP）。

业务逻辑（微行动承诺、咨询预约、对账等）由 `services/mcp-business` 提供，
Python 侧只负责按 MCP 协议调用，不再在本地实现业务状态机。
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from app.core.config import settings


class McpToolError(RuntimeError):
    """MCP 调用失败（协议错误、网络错误或工具返回 isError=true）。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "MCP_TOOL_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class McpBusinessClient:
    """业务 MCP 服务客户端（无状态 HTTP JSON-RPC）。"""

    def __init__(
        self,
        *,
        url: str | None = None,
        timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = url or settings.mcp_business_url
        self.timeout = timeout or settings.mcp_business_timeout_seconds
        self.transport = transport

    async def _post(self, method: str, params: dict[str, Any] | None = None) -> Any:
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex[:12],
            "method": method,
            "params": params or {},
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout, transport=self.transport
            ) as client:
                response = await client.post(self.url, json=payload)
        except httpx.HTTPError as exc:
            raise McpToolError(
                f"MCP 服务不可用：{exc}", code="MCP_UNAVAILABLE"
            ) from exc

        if response.status_code >= 400:
            raise McpToolError(
                f"MCP HTTP 错误：{response.status_code}",
                code="MCP_HTTP_ERROR",
                details={"status_code": response.status_code, "body": response.text[:300]},
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise McpToolError("MCP 响应不是合法 JSON", code="MCP_BAD_RESPONSE") from exc

        if not isinstance(body, dict):
            raise McpToolError("MCP 响应格式不正确", code="MCP_BAD_RESPONSE")
        error = body.get("error")
        if isinstance(error, dict):
            raw_data = error.get("data")
            data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
            raise McpToolError(
                str(error.get("message") or "MCP 请求失败"),
                code=str(data.get("code") or f"JSONRPC_{error.get('code', -32603)}"),
                details={"jsonrpc_error": error},
            )
        return body.get("result")

    async def initialize(self) -> dict[str, Any]:
        """MCP 握手：返回 protocolVersion / capabilities / serverInfo。"""
        result = await self._post(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "lumina-api", "version": "1.0.0"},
            },
        )
        return result if isinstance(result, dict) else {}

    async def list_tools(self) -> list[dict[str, Any]]:
        result = await self._post("tools/list")
        tools = (result or {}).get("tools") if isinstance(result, dict) else None
        return tools if isinstance(tools, list) else []

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """调用业务工具，返回 structuredContent；工具报错时抛 McpToolError。"""
        result = await self._post("tools/call", {"name": name, "arguments": arguments or {}})
        if not isinstance(result, dict):
            raise McpToolError("tools/call 响应格式不正确", code="MCP_BAD_RESPONSE")
        structured = result.get("structuredContent")
        if result.get("isError"):
            error: dict[str, Any] = {}
            if isinstance(structured, dict):
                maybe_error = structured.get("error")
                if isinstance(maybe_error, dict):
                    error = maybe_error
            code = str(error.get("code") or "MCP_TOOL_ERROR")
            message = str(error.get("message") or "MCP 工具执行失败")
            details = structured if isinstance(structured, dict) else {}
            raise McpToolError(message, code=code, details=details)
        return structured if isinstance(structured, dict) else {}


__all__ = ["McpBusinessClient", "McpToolError"]
