"""对话 API（基于 Agent Harness 的兼容层）。

保持旧客户端契约（/v1/chat/messages 非流式、/v1/chat/stream SSE），
底层改为 Harness Turn：
- 每次对话落一个 AgentTurn（状态机/事件日志/检查点/幂等/取消均可用）
- /stream 为真流式：generate 节点每产出一个 token 就写 message.delta 事件，
  这里尾随 turn_events 实时转成旧协议的 meta/delta/citation/action/done/error。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.api.deps import get_user_id
from app.core.config import settings
from app.core.errors import AppError, ValidationError
from app.db.session import session_scope
from app.harness import repository as repo
from app.harness.events import tail_turn_events
from app.harness.runtime import get_runner
from app.harness.state_machine import TurnStatus
from app.schemas.chat import (
    ChatFeedbackRequest,
    ChatRequest,
    ChatResponse,
    ChatSections,
    CitationOut,
)
from app.tools.catalog import get_tool

router = APIRouter()


# --------------------------------------------------------------------------- #
# Harness 适配
# --------------------------------------------------------------------------- #
async def _prepare_turn(user_id: str, payload: ChatRequest, mode: str) -> Any:
    if payload.tool_id and get_tool(payload.tool_id) is None:
        raise ValidationError(f"未知的工具：{payload.tool_id}")

    async with session_scope() as db:
        ws = await repo.ensure_default_workspace(db, user_id)
        await repo.get_or_create_session(
            db,
            session_id=payload.session_id,
            user_id=user_id,
            workspace_id=ws.id,
        )

    turn_input: dict[str, Any] = {
        "message": payload.message,
        "context": {
            "emotion_window_days": payload.context.emotion_window_days,
            "include_profile": payload.context.include_profile,
        },
        "tool_id": payload.tool_id or "",
        "workflow": "coach",
        "metadata": {"channel": "legacy_chat"},
    }
    turn, _ = await get_runner().create_turn(
        session_id=payload.session_id,
        user_id=user_id,
        payload=turn_input,
        mode=mode,
        idempotency_key=payload.idempotency_key,
    )
    return turn


def _turn_to_response(turn: Any) -> ChatResponse:
    if turn.status != TurnStatus.SUCCEEDED.value:
        err = turn.error or {}
        code = str(err.get("code") or "TURN_FAILED")
        message = str(err.get("message") or "回答暂时不可用，请稍后再试")
        raise AppError(message, code=code, status_code=502)

    output = turn.output or {}
    sections_raw = output.get("sections") or {}
    sections = ChatSections(
        empathy=str(sections_raw.get("empathy") or ""),
        insight=str(sections_raw.get("insight") or ""),
        evidence=str(sections_raw.get("evidence") or ""),
        action=str(sections_raw.get("action") or ""),
    )
    citations: list[CitationOut] = []
    for item in output.get("citations") or []:
        if not isinstance(item, dict):
            continue
        try:
            citations.append(CitationOut(**item))
        except Exception:
            continue
    usage: dict[str, int] = {}
    for key, value in (output.get("usage") or {}).items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            usage[str(key)] = int(value)
    return ChatResponse(
        message_id=str(output.get("message_id") or ""),
        content=str(output.get("content") or output.get("answer") or ""),
        sections=sections,
        citations=citations,
        usage=usage,
        cost_cny=float(output.get("cost_cny") or 0.0),
        prompt_version=str(output.get("prompt_version") or ""),
        safety=output.get("safety") or {},
        trace=output.get("trace") or [],
    )


# --------------------------------------------------------------------------- #
# 接口
# --------------------------------------------------------------------------- #
@router.post("/messages", response_model=ChatResponse)
async def create_message(
    payload: ChatRequest,
    user_id: str = Depends(get_user_id),
) -> ChatResponse:
    """非流式对话（便于自动化测试与内部调用）。"""
    turn = await _prepare_turn(user_id, payload, mode="sync")
    runner = get_runner()
    await runner.execute(turn.id)
    turn = await runner.get_turn(turn.id)
    return _turn_to_response(turn)


@router.post("/stream")
async def stream_message(
    payload: ChatRequest,
    user_id: str = Depends(get_user_id),
) -> StreamingResponse:
    """流式对话（SSE，真流式）。

    事件类型：meta / delta / citation / action / done / error
    """
    try:
        turn = await _prepare_turn(user_id, payload, mode="stream")
    except AppError as exc:
        return _sse_response(_error_stream(exc.to_payload()))

    async def event_source() -> AsyncIterator[str]:
        runner = get_runner()
        task = asyncio.create_task(runner.execute(turn.id))
        runner.registry.register(turn.id, task)

        message_id = ""
        terminal_seen = False
        section_filter = _SectionTagFilter()
        try:
            async for frame in tail_turn_events(
                turn.id,
                poll_interval=settings.harness_sse_poll_interval_ms / 1000,
                heartbeat_interval=settings.harness_sse_heartbeat_seconds,
                stop_on_pause=True,
            ):
                parsed = _parse_sse_frame(frame)
                if parsed is None:
                    continue
                event_type, data = parsed
                if event_type == "turn.created":
                    yield _sse(
                        "meta",
                        {
                            "turn_id": turn.id,
                            "session_id": payload.session_id,
                            "prompt_version": "",
                            "usage": {},
                            "cost_cny": 0.0,
                        },
                    )
                elif event_type == "message.delta":
                    cleaned = section_filter.feed(str(data.get("text") or ""))
                    if cleaned:
                        yield _sse("delta", {"text": cleaned})
                elif event_type == "citations":
                    for item in data.get("items") or []:
                        if isinstance(item, dict):
                            yield _sse("citation", item)
                elif event_type == "message.completed":
                    message_id = str(data.get("message_id") or message_id)
                elif event_type == "human.review_required":
                    yield _sse(
                        "meta",
                        {
                            "turn_id": turn.id,
                            "session_id": payload.session_id,
                            "human_review": True,
                        },
                    )
                elif event_type == "turn.completed":
                    tail = section_filter.flush()
                    if tail:
                        yield _sse("delta", {"text": tail})
                    output = data.get("output") or {}
                    message_id = str(
                        data.get("message_id") or output.get("message_id") or message_id
                    )
                    action_text = str(
                        data.get("micro_action")
                        or output.get("micro_action")
                        or (output.get("sections") or {}).get("action")
                        or ""
                    )
                    if action_text:
                        yield _sse("action", {"text": action_text})
                    usage = {
                        str(k): int(v)
                        for k, v in (output.get("usage") or {}).items()
                        if isinstance(v, (int, float)) and not isinstance(v, bool)
                    }
                    yield _sse(
                        "meta",
                        {
                            "message_id": message_id,
                            "turn_id": turn.id,
                            "prompt_version": output.get("prompt_version", ""),
                            "usage": usage,
                            "cost_cny": float(output.get("cost_cny") or 0.0),
                        },
                    )
                    yield _sse("done", {"message_id": message_id, "turn_id": turn.id})
                    terminal_seen = True
                    return
                elif event_type in ("turn.failed", "turn.cancelled", "turn.timed_out"):
                    err = data.get("error") or {}
                    yield _sse(
                        "error",
                        {
                            "code": str(err.get("code") or event_type),
                            "message": str(err.get("message") or "回答生成失败"),
                        },
                    )
                    terminal_seen = True
                    return

            if not terminal_seen:
                turn_now = await runner.get_turn(turn.id)
                if turn_now.status == TurnStatus.WAITING_HUMAN.value:
                    yield _sse(
                        "meta",
                        {
                            "turn_id": turn.id,
                            "message_id": message_id,
                            "human_review": True,
                        },
                    )
                    yield _sse(
                        "done",
                        {
                            "message_id": message_id,
                            "turn_id": turn.id,
                            "human_review": True,
                        },
                    )
                elif turn_now.status in (
                    TurnStatus.FAILED.value,
                    TurnStatus.CANCELLED.value,
                    TurnStatus.TIMED_OUT.value,
                ):
                    err = turn_now.error or {}
                    yield _sse(
                        "error",
                        {
                            "code": str(err.get("code") or "TURN_FAILED"),
                            "message": str(err.get("message") or "回答生成失败"),
                        },
                    )
                else:
                    yield _sse("done", {"message_id": message_id, "turn_id": turn.id})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            yield _sse("error", {"code": "INTERNAL", "message": str(exc)})

    return _sse_response(event_source())


@router.post("/feedback")
async def submit_feedback(
    payload: ChatFeedbackRequest,
    user_id: str = Depends(get_user_id),  # noqa: ARG001
) -> dict[str, Any]:
    """记录用户对某条回复的反馈（写入 assistant message.meta.feedback）。"""
    async with session_scope() as db:
        message = await repo.get_message(db, payload.message_id)
        if message is not None:
            meta = dict(message.meta or {})
            from datetime import UTC, datetime

            meta["feedback"] = {
                "rating": payload.rating,
                "reason_code": payload.reason_code,
                "comment": payload.comment,
                "created_at": datetime.now(UTC).isoformat(),
            }
            message.meta = meta
    return {"ok": True}


# --------------------------------------------------------------------------- #
# SSE 工具
# --------------------------------------------------------------------------- #
def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


_SECTION_TAGS = ("共情", "洞察", "依据", "微行动")


class _SectionTagFilter:
    """流式过滤四段式协议标签。

    - 去掉 `<共情>`/`<洞察>`/`<依据>`/`<微行动>` 等标签，段落之间恰好补一个空行；
    - 「微行动」段落由 action 事件单独下发，正文流里不重复输出；
    - 支持标签被切分到多个 delta 分块（缓存不完整的 `<...`）并丢弃段落首尾多余空白。
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._skip = False
        self._trim_leading = False
        self._need_sep = False
        self._emitted_any = False
        self._pending_ws = ""

    def _append_text(self, out: list[str], text: str) -> None:
        if self._skip or not text:
            return
        if self._trim_leading:
            text = text.lstrip()
            if not text:
                return
            self._trim_leading = False
        if self._need_sep:
            out.append("\n\n")
            self._need_sep = False
        self._emitted_any = True
        combined = self._pending_ws + text
        stripped = combined.rstrip()
        if not stripped:
            self._pending_ws = combined
            return
        self._pending_ws = combined[len(stripped) :]
        out.append(stripped)

    def _handle_tag(self, token: str) -> bool:
        if len(token) < 3 or token[0] != "<" or token[-1] != ">":
            return False
        inner = token[1:-1]
        closing = inner.startswith("/")
        name = inner[1:] if closing else inner
        if name not in _SECTION_TAGS:
            return False
        if name == "微行动":
            self._skip = not closing
            self._pending_ws = ""
            self._trim_leading = False
            return True
        self._skip = False
        self._pending_ws = ""
        if closing:
            self._trim_leading = False
            return True
        # 新段落开始：首段不加分隔，后续段落与上一段之间补空行
        self._need_sep = self._emitted_any
        self._trim_leading = True
        return True

    def feed(self, text: str) -> str:
        data = self._buffer + text
        self._buffer = ""
        out: list[str] = []
        i = 0
        n = len(data)
        while i < n:
            lt = data.find("<", i)
            if lt == -1:
                self._append_text(out, data[i:])
                break
            if lt > i:
                self._append_text(out, data[i:lt])
            gt = data.find(">", lt + 1)
            if gt == -1:
                self._buffer = data[lt:]
                break
            token = data[lt : gt + 1]
            if not self._handle_tag(token):
                self._append_text(out, token)
            i = gt + 1
        return "".join(out)

    def flush(self) -> str:
        rest = self._buffer
        self._buffer = ""
        if not rest or self._skip:
            return ""
        return rest


async def _error_stream(payload: dict[str, Any]) -> AsyncIterator[str]:
    yield _sse("error", payload)


def _sse_response(gen: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _parse_sse_frame(frame: str) -> tuple[str, dict[str, Any]] | None:
    event = "message"
    data_lines: list[str] = []
    for line in frame.split("\n"):
        if line.startswith(":"):
            return None
        if line.startswith("event:"):
            event = line[len("event:") :].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].strip())
    if not data_lines:
        return None
    try:
        data = json.loads("\n".join(data_lines))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return event, data
