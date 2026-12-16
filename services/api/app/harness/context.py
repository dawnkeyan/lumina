"""Harness 运行时上下文（contextvar）。

用途：
1. `stream_sink`：让业务节点（如 generate_node）在 Harness 执行期间感知到
   「当前需要真流式输出」，把增量 token 交给 sink（由 runner 写成 message.delta 事件）。
2. `runtime_context`：把当前 turn/session/user 暴露给工具调用、MCP 客户端等，
   用于记录 ToolCall 与审计信息。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

StreamSink = Callable[[str], Awaitable[None]]


@dataclass(slots=True)
class RuntimeContext:
    turn_id: str
    session_id: str
    workspace_id: str
    user_id: str
    extra: dict[str, Any]


_stream_sink: ContextVar[StreamSink | None] = ContextVar("harness_stream_sink", default=None)
_runtime_ctx: ContextVar[RuntimeContext | None] = ContextVar("harness_runtime_ctx", default=None)


def get_stream_sink() -> StreamSink | None:
    return _stream_sink.get()


def set_stream_sink(sink: StreamSink | None) -> Token[StreamSink | None]:
    return _stream_sink.set(sink)


def reset_stream_sink(token: Token[StreamSink | None]) -> None:
    _stream_sink.reset(token)


def get_runtime_context() -> RuntimeContext | None:
    return _runtime_ctx.get()


def set_runtime_context(ctx: RuntimeContext | None) -> Token[RuntimeContext | None]:
    return _runtime_ctx.set(ctx)


def reset_runtime_context(token: Token[RuntimeContext | None]) -> None:
    _runtime_ctx.reset(token)
