"""Turn 事件日志：追加写入、SSE 格式化、尾随与 Last-Event-ID 重放。

设计要点：
- 事件是 append-only 的（turn_events），seq 在单个 turn 内严格递增；
- SSE 的 `id:` 字段即 seq，客户端断线重连时带 Last-Event-ID 即可精确续传；
- 实时推送不依赖 pub/sub：以短轮询尾随数据库即可（本地/单机足够可靠，
  且断线重连天然就是读库重放，不需要额外维护内存缓冲）。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.logging import get_logger
from app.db.session import session_scope
from app.harness import repository as repo
from app.harness.models import AgentTurn, TurnEvent
from app.harness.state_machine import (
    PAUSE_EVENT_TYPES,
    TERMINAL_EVENT_TYPES,
    TERMINAL_STATUSES,
    TurnEventType,
    TurnStatus,
)

logger = get_logger(__name__)


def _event_name(event_type: TurnEventType | str) -> str:
    if isinstance(event_type, TurnEventType):
        return event_type.value
    return str(event_type)


def event_to_sse(
    seq: int,
    event_type: str,
    payload: dict[str, Any] | None = None,
) -> str:
    """把一条事件编码为 SSE 帧（含 id，支持 Last-Event-ID 重放）。"""
    data = json.dumps(payload or {}, ensure_ascii=False, default=str)
    return f"id: {seq}\nevent: {event_type}\ndata: {data}\n\n"


def event_model_to_sse(event: TurnEvent) -> str:
    return event_to_sse(event.seq, event.event_type, event.payload or {})


async def append_event_standalone(
    turn_id: str,
    event_type: TurnEventType | str,
    payload: dict[str, Any] | None = None,
) -> TurnEvent:
    """在独立事务中追加一条事件。

    seq 通过 `max(seq)+1` 分配；极端并发（如 API 与 runner 同时写）
    可能撞唯一约束，这里做有限次重试来收敛。
    """
    last_exc: Exception | None = None
    for attempt in range(5):
        try:
            async with session_scope() as db:
                seq = await repo.next_event_seq(db, turn_id)
                event = TurnEvent(
                    turn_id=turn_id,
                    seq=seq,
                    event_type=_event_name(event_type),
                    payload=payload or {},
                )
                db.add(event)
                await db.flush()
                await db.refresh(event)
                return event
        except IntegrityError as exc:
            last_exc = exc
            await asyncio.sleep(0.01 * (attempt + 1))
        except Exception as exc:
            last_exc = exc
            break
    logger.error("append_event_failed", turn_id=turn_id, error=str(last_exc))
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("append_event_failed")


class EventEmitter:
    """Turn 执行期间的事件发射器（保证 seq 单调递增）。"""

    def __init__(self, turn_id: str) -> None:
        self.turn_id = turn_id

    async def emit(
        self,
        event_type: TurnEventType | str,
        payload: dict[str, Any] | None = None,
    ) -> TurnEvent:
        return await append_event_standalone(self.turn_id, event_type, payload)


async def tail_turn_events(
    turn_id: str,
    *,
    after_seq: int = 0,
    poll_interval: float = 0.08,
    heartbeat_interval: float = 10.0,
    stop_on_pause: bool = False,
    max_poll_events: int = 200,
) -> AsyncIterator[str]:
    """尾随一个 Turn 的事件流，直到 Turn 到达终态（或挂起）。

    已结束的 Turn 也能正常输出（先重放历史事件再关闭），
    因此兼作「流式重放」接口。
    """
    last_seq = max(0, after_seq)
    last_heartbeat = time.monotonic()

    while True:
        async with session_scope() as db:
            events = await repo.list_events(db, turn_id, after_seq=last_seq, limit=max_poll_events)
            status = (
                await db.execute(select(AgentTurn.status).where(AgentTurn.id == turn_id))
            ).scalar_one_or_none()

        if events:
            paused = False
            for event in events:
                if event.seq <= last_seq:
                    continue
                last_seq = event.seq
                yield event_model_to_sse(event)
                if stop_on_pause and event.event_type in PAUSE_EVENT_TYPES:
                    paused = True
                if event.event_type in TERMINAL_EVENT_TYPES:
                    return
            if paused:
                return
            continue

        if status is None:
            return
        if status in {s.value for s in TERMINAL_STATUSES} or (
            stop_on_pause and status in {TurnStatus.WAITING_HUMAN.value, TurnStatus.WAITING_TOOL.value}
        ):
            # 终态兜底再拉一次，避免「状态已提交、事件尚未被读到」的边界
            async with session_scope() as db:
                tail = await repo.list_events(
                    db, turn_id, after_seq=last_seq, limit=max_poll_events
                )
            for event in tail:
                if event.seq <= last_seq:
                    continue
                last_seq = event.seq
                yield event_model_to_sse(event)
            return

        now = time.monotonic()
        if heartbeat_interval > 0 and now - last_heartbeat >= heartbeat_interval:
            last_heartbeat = now
            yield ": keep-alive\n\n"
        await asyncio.sleep(poll_interval)


__all__ = [
    "EventEmitter",
    "append_event_standalone",
    "event_model_to_sse",
    "event_to_sse",
    "tail_turn_events",
]
