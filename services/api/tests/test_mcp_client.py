"""MCP 业务服务客户端单测（不依赖真实 Java 服务）。"""

from __future__ import annotations

import json

import httpx
import pytest
from app.mcp.client import McpBusinessClient, McpToolError


def _mock_transport(handler):
    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_initialize_and_list_tools() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["method"] == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "serverInfo": {"name": "lumina-mcp-business"},
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"tools": [{"name": "create_commitment"}]},
            },
        )

    client = McpBusinessClient(
        url="http://mcp.test/mcp", transport=_mock_transport(handler)
    )
    init = await client.initialize()
    assert init["protocolVersion"] == "2025-03-26"
    tools = await client.list_tools()
    assert tools[0]["name"] == "create_commitment"


@pytest.mark.asyncio
async def test_call_tool_returns_structured_content() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["method"] == "tools/call"
        assert body["params"]["name"] == "create_commitment"
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "content": [{"type": "text", "text": "ok"}],
                    "structuredContent": {
                        "commitment": {"id": "cm_1", "status": "CREATED"},
                        "idempotentReplay": False,
                    },
                    "isError": False,
                },
            },
        )

    client = McpBusinessClient(
        url="http://mcp.test/mcp", transport=_mock_transport(handler)
    )
    result = await client.call_tool(
        "create_commitment", {"userId": "u1", "title": "t", "actionText": "a"}
    )
    assert result["commitment"]["id"] == "cm_1"


@pytest.mark.asyncio
async def test_call_tool_error_and_protocol_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        name = body["params"]["name"]
        if name == "bad_transition":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [{"type": "text", "text": "INVALID_TRANSITION"}],
                        "structuredContent": {
                            "error": {
                                "code": "INVALID_TRANSITION",
                                "message": "非法状态流转",
                            }
                        },
                        "isError": True,
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "error": {"code": -32602, "message": "Unknown tool: nope"},
            },
        )

    client = McpBusinessClient(
        url="http://mcp.test/mcp", transport=_mock_transport(handler)
    )
    with pytest.raises(McpToolError) as tool_err:
        await client.call_tool("bad_transition", {})
    assert tool_err.value.code == "INVALID_TRANSITION"

    with pytest.raises(McpToolError) as protocol_err:
        await client.call_tool("nope", {})
    assert protocol_err.value.code == "JSONRPC_-32602"
