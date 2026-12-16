"""Agent Harness REST + SSE API。

核心能力：
- Workspace / Session / Turn / Message / ToolCall / Artifact 完整资源模型
- 一次 Turn 支持 sync / async / stream 三种执行模式
- 幂等（Idempotency-Key 或 body.idempotency_key，按 session 维度唯一）
- 取消 / 超时 / 重试（新建 Turn，可带断点）/ 断点恢复（同一 Turn）
- 事件日志查询与 SSE 流式重放（Last-Event-ID / after_seq）
- 人工审核：waiting_human -> human-decision -> 恢复执行
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse

from app.api.deps import get_user_id
from app.core.config import settings
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.db.session import session_scope
from app.harness import repository as repo
from app.harness.events import append_event_standalone, tail_turn_events
from app.harness.runtime import get_dispatcher, get_runner
from app.harness.state_machine import (
    RESUMABLE_STATUSES,
    TERMINAL_STATUSES,
    TurnEventType,
    TurnStatus,
    is_terminal,
)
from app.schemas.harness import (
    ArtifactOut,
    EventListOut,
    HumanDecisionRequest,
    MessageOut,
    SessionCreate,
    SessionOut,
    ToolCallOut,
    TurnCreate,
    TurnOut,
    TurnResumeRequest,
    TurnRetryRequest,
    WorkspaceCreate,
    WorkspaceOut,
    artifact_to_out,
    event_to_out,
    message_to_out,
    session_to_out,
    tool_call_to_out,
    turn_to_out,
    workspace_to_out,
)
from app.tools.catalog import get_tool

router = APIRouter()

# 后台任务引用集合：避免 asyncio.create_task 的返回值被 GC
_background_tasks: set[asyncio.Task[Any]] = set()


def _spawn_background(coro: Any) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


# --------------------------------------------------------------------------- #
# 内部工具
# --------------------------------------------------------------------------- #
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


async def _get_session_checked(session_id: str, user_id: str) -> Any:
    async with session_scope() as db:
        session_row = await repo.get_session(db, session_id, user_id=user_id)
        if session_row is None:
            raise NotFoundError("会话不存在")
        return session_row


async def _get_turn_checked(turn_id: str, user_id: str) -> Any:
    async with session_scope() as db:
        turn = await repo.get_turn(db, turn_id)
        if turn is None:
            raise NotFoundError("Turn 不存在")
        if turn.user_id != user_id:
            from app.core.errors import ForbiddenError

            raise ForbiddenError("无权访问该 Turn")
        return turn


async def _wait_for_turn(turn_id: str, timeout_seconds: float = 120.0) -> Any:
    deadline = time.monotonic() + timeout_seconds
    runner = get_runner()
    while True:
        turn = await runner.get_turn(turn_id)
        status = TurnStatus(turn.status)
        if status in TERMINAL_STATUSES or status in {
            TurnStatus.WAITING_HUMAN,
            TurnStatus.WAITING_TOOL,
        }:
            return turn
        if time.monotonic() >= deadline:
            return turn
        await asyncio.sleep(0.1)


async def _stream_turn_frames(
    turn_id: str,
    *,
    after_seq: int = 0,
    start: bool = False,
    resume: bool = False,
    stop_on_pause: bool = False,
) -> AsyncIterator[str]:
    runner = get_runner()
    if start:
        task = asyncio.create_task(runner.execute(turn_id, resume=resume))
        runner.registry.register(turn_id, task)
    async for frame in tail_turn_events(
        turn_id,
        after_seq=after_seq,
        poll_interval=settings.harness_sse_poll_interval_ms / 1000,
        heartbeat_interval=settings.harness_sse_heartbeat_seconds,
        stop_on_pause=stop_on_pause,
    ):
        yield frame


async def _dispatch_created_turn(
    turn: Any,
    mode: str,
    *,
    created: bool,
    response: Response,
    timeout_seconds: int | None,
) -> Any:
    """按 mode 执行一个刚创建（或幂等命中）的 Turn。"""
    runner = get_runner()
    turn_id = turn.id
    if mode == "stream":
        return _sse_response(_stream_turn_frames(turn_id, start=not is_terminal(turn.status)))
    if mode == "async":
        if not is_terminal(turn.status) and not await get_dispatcher().enqueue(turn_id):
            _spawn_background(runner.execute(turn_id))
        response.status_code = 202 if created else 200
        return turn_to_out(await runner.get_turn(turn_id))
    # sync
    if not is_terminal(turn.status) and turn.status != TurnStatus.WAITING_HUMAN.value:
        await runner.execute(turn_id)
        turn = await runner.get_turn(turn_id)
    elif not created:
        turn = await _wait_for_turn(
            turn_id, float(timeout_seconds or settings.harness_default_timeout_seconds)
        )
    response.status_code = 201 if created else 200
    return turn_to_out(turn)


async def _dispatch_resumed_turn(
    turn: Any,
    mode: str,
    *,
    timeout_seconds: int | None,
    response: Response,
    after_seq: int = 0,
) -> Any:
    runner = get_runner()
    turn_id = turn.id
    if mode == "stream":
        return _sse_response(
            _stream_turn_frames(turn_id, after_seq=after_seq, start=True, resume=True)
        )
    if mode == "async":
        if not await get_dispatcher().enqueue(
            turn_id, resume=True, timeout_seconds=timeout_seconds
        ):
            _spawn_background(
                runner.execute(turn_id, resume=True, timeout_seconds=timeout_seconds)
            )
        response.status_code = 202
        return turn_to_out(await runner.get_turn(turn_id))
    await runner.execute(turn_id, resume=True, timeout_seconds=timeout_seconds)
    return turn_to_out(await runner.get_turn(turn_id))


# --------------------------------------------------------------------------- #
# Workspace
# --------------------------------------------------------------------------- #
@router.post("/workspaces", response_model=WorkspaceOut, status_code=201)
async def create_workspace(
    payload: WorkspaceCreate,
    user_id: str = Depends(get_user_id),
) -> WorkspaceOut:
    async with session_scope() as db:
        ws = await repo.create_workspace(
            db,
            owner_id=user_id,
            name=payload.name,
            description=payload.description,
            config=payload.config,
        )
        return workspace_to_out(ws)


@router.get("/workspaces", response_model=list[WorkspaceOut])
async def list_workspaces(
    limit: int = Query(default=50, ge=1, le=200),
    user_id: str = Depends(get_user_id),
) -> list[WorkspaceOut]:
    async with session_scope() as db:
        rows = await repo.list_workspaces(db, user_id, limit=limit)
        return [workspace_to_out(ws) for ws in rows]


@router.get("/workspaces/{workspace_id}", response_model=WorkspaceOut)
async def get_workspace(
    workspace_id: str,
    user_id: str = Depends(get_user_id),
) -> WorkspaceOut:
    async with session_scope() as db:
        ws = await repo.get_workspace(db, workspace_id, owner_id=user_id)
        if ws is None:
            raise NotFoundError("工作区不存在")
        return workspace_to_out(ws)


# --------------------------------------------------------------------------- #
# Session
# --------------------------------------------------------------------------- #
@router.post("/sessions", response_model=SessionOut, status_code=201)
async def create_session(
    payload: SessionCreate,
    user_id: str = Depends(get_user_id),
) -> SessionOut:
    async with session_scope() as db:
        if payload.workspace_id:
            ws = await repo.get_workspace(db, payload.workspace_id, owner_id=user_id)
            if ws is None:
                raise NotFoundError("工作区不存在")
        else:
            ws = await repo.ensure_default_workspace(db, user_id)

        if payload.session_id:
            existing = await repo.get_session(db, payload.session_id, user_id=user_id)
            if existing is not None:
                return session_to_out(existing)
        session_row = await repo.create_session(
            db,
            workspace_id=ws.id,
            user_id=user_id,
            title=payload.title,
            meta=payload.meta,
            session_id=payload.session_id,
        )
        return session_to_out(session_row)


@router.get("/sessions", response_model=list[SessionOut])
async def list_sessions(
    workspace_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user_id: str = Depends(get_user_id),
) -> list[SessionOut]:
    async with session_scope() as db:
        rows = await repo.list_sessions(
            db, user_id=user_id, workspace_id=workspace_id, limit=limit, offset=offset
        )
        return [session_to_out(row) for row in rows]


@router.get("/sessions/{session_id}", response_model=SessionOut)
async def get_session(
    session_id: str,
    user_id: str = Depends(get_user_id),
) -> SessionOut:
    session_row = await _get_session_checked(session_id, user_id)
    return session_to_out(session_row)


@router.get("/sessions/{session_id}/messages", response_model=list[MessageOut])
async def list_session_messages(
    session_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user_id: str = Depends(get_user_id),
) -> list[MessageOut]:
    await _get_session_checked(session_id, user_id)
    async with session_scope() as db:
        rows = await repo.list_messages(db, session_id=session_id, limit=limit, offset=offset)
        return [message_to_out(row) for row in rows]


@router.get("/sessions/{session_id}/turns", response_model=list[TurnOut])
async def list_session_turns(
    session_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user_id: str = Depends(get_user_id),
) -> list[TurnOut]:
    await _get_session_checked(session_id, user_id)
    async with session_scope() as db:
        rows = await repo.list_turns(
            db, session_id=session_id, limit=limit, offset=offset
        )
        return [turn_to_out(row) for row in rows]


# --------------------------------------------------------------------------- #
# Turn 创建（sync / async / stream）
# --------------------------------------------------------------------------- #
@router.post("/sessions/{session_id}/turns")
async def create_turn(
    session_id: str,
    payload: TurnCreate,
    request: Request,
    response: Response,
    user_id: str = Depends(get_user_id),
) -> Any:
    if payload.tool_id and get_tool(payload.tool_id) is None:
        raise ValidationError(f"未知的工具：{payload.tool_id}")

    header_key = request.headers.get("Idempotency-Key") or request.headers.get(
        "idempotency-key"
    )
    idempotency_key = header_key or payload.idempotency_key
    if idempotency_key and len(idempotency_key) > 128:
        raise ValidationError("Idempotency-Key 过长（最多 128 字符）")

    await _get_session_checked(session_id, user_id)

    turn_input: dict[str, Any] = {
        "message": payload.message,
        "context": payload.context.model_dump(),
        "tool_id": payload.tool_id or "",
        "workflow": payload.workflow,
        "metadata": payload.metadata,
        "auto_commit_action": payload.auto_commit_action,
        "force_hitl": payload.force_hitl,
    }

    runner = get_runner()
    turn, created = await runner.create_turn(
        session_id=session_id,
        user_id=user_id,
        payload=turn_input,
        mode=payload.mode,
        idempotency_key=idempotency_key,
        parent_turn_id=payload.parent_turn_id,
        timeout_seconds=payload.timeout_seconds,
        max_retries=payload.max_retries,
    )
    return await _dispatch_created_turn(
        turn,
        payload.mode,
        created=created,
        response=response,
        timeout_seconds=payload.timeout_seconds,
    )


# --------------------------------------------------------------------------- #
# Turn 查询
# --------------------------------------------------------------------------- #
@router.get("/turns/{turn_id}", response_model=TurnOut)
async def get_turn(
    turn_id: str,
    user_id: str = Depends(get_user_id),
) -> TurnOut:
    turn = await _get_turn_checked(turn_id, user_id)
    return turn_to_out(turn)


@router.post("/turns/{turn_id}/cancel", response_model=TurnOut)
async def cancel_turn(
    turn_id: str,
    user_id: str = Depends(get_user_id),
) -> TurnOut:
    turn = await get_runner().request_cancel(turn_id, user_id=user_id)
    return turn_to_out(turn)


@router.post("/turns/{turn_id}/retry")
async def retry_turn(
    turn_id: str,
    response: Response,
    payload: TurnRetryRequest | None = None,
    user_id: str = Depends(get_user_id),
) -> Any:
    body = payload or TurnRetryRequest()
    runner = get_runner()
    turn, created = await runner.retry_turn(
        turn_id,
        user_id=user_id,
        mode=body.mode,
        timeout_seconds=body.timeout_seconds,
        input_patch=body.input_patch,
    )
    return await _dispatch_created_turn(
        turn,
        body.mode,
        created=created,
        response=response,
        timeout_seconds=body.timeout_seconds,
    )


@router.post("/turns/{turn_id}/resume")
async def resume_turn(
    turn_id: str,
    response: Response,
    payload: TurnResumeRequest | None = None,
    user_id: str = Depends(get_user_id),
) -> Any:
    body = payload or TurnResumeRequest()
    current = await _get_turn_checked(turn_id, user_id)
    status = TurnStatus(current.status)
    if status not in RESUMABLE_STATUSES:
        raise ConflictError(f"Turn 当前状态为 {current.status}，不可恢复")
    mode = body.mode or (current.mode if current.mode in ("sync", "async", "stream") else "sync")
    runner = get_runner()
    turn = await runner.resume_turn(
        turn_id,
        user_id=user_id,
        mode=mode,
        timeout_seconds=body.timeout_seconds,
        input_patch=body.input_patch,
    )
    return await _dispatch_resumed_turn(
        turn,
        mode,
        timeout_seconds=body.timeout_seconds,
        response=response,
    )


@router.post("/turns/{turn_id}/human-decision")
async def human_decision(
    turn_id: str,
    payload: HumanDecisionRequest,
    response: Response,
    user_id: str = Depends(get_user_id),
) -> Any:
    current = await _get_turn_checked(turn_id, user_id)
    if current.status != TurnStatus.WAITING_HUMAN.value:
        raise ConflictError(f"Turn 当前状态为 {current.status}，不处于等待人工审核状态")

    decision_payload = {
        "decision": payload.decision,
        "note": payload.note,
        "reviewer_id": user_id,
    }
    await append_event_standalone(turn_id, TurnEventType.HUMAN_DECISION, decision_payload)

    runner = get_runner()
    turn = await runner.resume_turn(
        turn_id,
        user_id=user_id,
        mode=payload.mode,
        timeout_seconds=payload.timeout_seconds,
        input_patch={"human_decision": decision_payload},
    )
    return await _dispatch_resumed_turn(
        turn,
        payload.mode,
        timeout_seconds=payload.timeout_seconds,
        response=response,
    )


# --------------------------------------------------------------------------- #
# Turn 子资源与事件
# --------------------------------------------------------------------------- #
@router.get("/turns/{turn_id}/messages", response_model=list[MessageOut])
async def get_turn_messages(
    turn_id: str,
    user_id: str = Depends(get_user_id),
) -> list[MessageOut]:
    turn = await _get_turn_checked(turn_id, user_id)
    async with session_scope() as db:
        rows = await repo.list_messages(db, session_id=turn.session_id, limit=500)
        return [message_to_out(row) for row in rows if row.turn_id == turn_id]


@router.get("/turns/{turn_id}/tool-calls", response_model=list[ToolCallOut])
async def get_turn_tool_calls(
    turn_id: str,
    user_id: str = Depends(get_user_id),
) -> list[ToolCallOut]:
    await _get_turn_checked(turn_id, user_id)
    async with session_scope() as db:
        rows = await repo.list_tool_calls(db, turn_id)
        return [tool_call_to_out(row) for row in rows]


@router.get("/turns/{turn_id}/artifacts", response_model=list[ArtifactOut])
async def get_turn_artifacts(
    turn_id: str,
    user_id: str = Depends(get_user_id),
) -> list[ArtifactOut]:
    await _get_turn_checked(turn_id, user_id)
    async with session_scope() as db:
        rows = await repo.list_artifacts(db, turn_id)
        return [artifact_to_out(row) for row in rows]


@router.get("/turns/{turn_id}/events", response_model=EventListOut)
async def get_turn_events(
    turn_id: str,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=2000),
    user_id: str = Depends(get_user_id),
) -> EventListOut:
    await _get_turn_checked(turn_id, user_id)
    async with session_scope() as db:
        events = await repo.list_events(db, turn_id, after_seq=after_seq, limit=limit)
        return EventListOut(
            turn_id=turn_id,
            items=[event_to_out(event) for event in events],
            last_seq=events[-1].seq if events else after_seq,
        )


@router.get("/turns/{turn_id}/trace")
async def get_turn_trace(
    turn_id: str,
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    turn = await _get_turn_checked(turn_id, user_id)
    async with session_scope() as db:
        checkpoints = await repo.list_checkpoints(db, turn_id)
        events = await repo.list_events(db, turn_id, limit=2000)
    output = turn.output or {}
    return {
        "turn_id": turn.id,
        "session_id": turn.session_id,
        "status": turn.status,
        "current_step": turn.current_step,
        "retry_of": turn.retry_of,
        "checkpoints": [
            {"step": cp.step, "created_at": cp.created_at} for cp in checkpoints
        ],
        "events": [
            {"seq": ev.seq, "event_type": ev.event_type, "created_at": ev.created_at}
            for ev in events
        ],
        "node_trace": output.get("trace", []),
        "usage": output.get("usage", {}),
        "search_diagnostics": output.get("search_diagnostics", {}),
    }


@router.get("/turns/{turn_id}/stream")
async def stream_turn_events(
    turn_id: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    user_id: str = Depends(get_user_id),
) -> StreamingResponse:
    await _get_turn_checked(turn_id, user_id)
    start_seq = after_seq
    last_event_id = request.headers.get("last-event-id") or request.headers.get(
        "Last-Event-ID"
    )
    if last_event_id:
        candidate = last_event_id.strip()
        if candidate.isdigit():
            start_seq = max(start_seq, int(candidate))
    return _sse_response(
        _stream_turn_frames(turn_id, after_seq=start_seq, start=False)
    )
