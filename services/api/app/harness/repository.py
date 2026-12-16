"""Harness 数据访问层（纯 CRUD + 幂等/状态流转原语）。

约定：本模块函数只操作传入的 AsyncSession，不管理事务边界，
事务由调用方（API 层或 runner 的 session_scope）负责提交/回滚。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, ForbiddenError
from app.harness.ids import new_id
from app.harness.models import (
    AgentArtifact,
    AgentMessage,
    AgentSession,
    AgentToolCall,
    AgentTurn,
    AgentWorkspace,
    TurnCheckpoint,
    TurnEvent,
)
from app.harness.state_machine import TurnEventType, TurnStatus, ensure_transition


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _event_name(event_type: TurnEventType | str) -> str:
    if isinstance(event_type, TurnEventType):
        return event_type.value
    return str(event_type)


def canonical_hash(payload: dict[str, Any]) -> str:
    """对请求做规范化 JSON 摘要，用于幂等键冲突检测。"""
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Workspace
# --------------------------------------------------------------------------- #
async def ensure_default_workspace(
    db: AsyncSession, owner_id: str, name: str = "default"
) -> AgentWorkspace:
    """获取或创建用户的默认工作区。"""
    existing = (
        await db.execute(
            select(AgentWorkspace).where(
                AgentWorkspace.owner_id == owner_id, AgentWorkspace.name == name
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    workspace = AgentWorkspace(
        id=new_id("w"),
        owner_id=owner_id,
        name=name,
        description="默认工作区",
        config={},
    )
    try:
        async with db.begin_nested():
            db.add(workspace)
            await db.flush()
    except IntegrityError:
        existing = (
            await db.execute(
                select(AgentWorkspace).where(
                    AgentWorkspace.owner_id == owner_id, AgentWorkspace.name == name
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            raise
        return existing
    return workspace


async def create_workspace(
    db: AsyncSession,
    *,
    owner_id: str,
    name: str,
    description: str = "",
    config: dict[str, Any] | None = None,
) -> AgentWorkspace:
    existing = (
        await db.execute(
            select(AgentWorkspace).where(
                AgentWorkspace.owner_id == owner_id, AgentWorkspace.name == name
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(f"工作区已存在：{name}")
    workspace = AgentWorkspace(
        id=new_id("w"),
        owner_id=owner_id,
        name=name,
        description=description,
        config=config or {},
    )
    db.add(workspace)
    await db.flush()
    return workspace


async def get_workspace(
    db: AsyncSession, workspace_id: str, *, owner_id: str | None = None
) -> AgentWorkspace | None:
    workspace = await db.get(AgentWorkspace, workspace_id)
    if workspace is None:
        return None
    if owner_id is not None and workspace.owner_id != owner_id:
        raise ForbiddenError("无权访问该工作区")
    return workspace


async def list_workspaces(
    db: AsyncSession, owner_id: str, *, limit: int = 50
) -> list[AgentWorkspace]:
    rows = await db.execute(
        select(AgentWorkspace)
        .where(AgentWorkspace.owner_id == owner_id)
        .order_by(AgentWorkspace.created_at.desc())
        .limit(limit)
    )
    return list(rows.scalars().all())


# --------------------------------------------------------------------------- #
# Session
# --------------------------------------------------------------------------- #
async def create_session(
    db: AsyncSession,
    *,
    workspace_id: str,
    user_id: str,
    title: str | None = None,
    meta: dict[str, Any] | None = None,
    session_id: str | None = None,
) -> AgentSession:
    session = AgentSession(
        id=session_id or new_id("s"),
        workspace_id=workspace_id,
        user_id=user_id,
        title=title,
        status="active",
        meta=meta or {},
    )
    db.add(session)
    await db.flush()
    return session


async def get_session(
    db: AsyncSession, session_id: str, *, user_id: str | None = None
) -> AgentSession | None:
    session = await db.get(AgentSession, session_id)
    if session is None:
        return None
    if user_id is not None and session.user_id != user_id:
        raise ForbiddenError("无权访问该会话")
    return session


async def get_or_create_session(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    workspace_id: str | None = None,
    title: str | None = None,
) -> AgentSession:
    """按客户端给定的 session_id 获取或创建会话（兼容旧 /v1/chat 契约）。"""
    existing = await db.get(AgentSession, session_id)
    if existing is not None:
        if existing.user_id != user_id:
            raise ForbiddenError("无权访问该会话")
        return existing

    if workspace_id is None:
        workspace = await ensure_default_workspace(db, user_id)
        workspace_id = workspace.id
    else:
        found_workspace = await get_workspace(db, workspace_id, owner_id=user_id)
        if found_workspace is None:
            raise ConflictError("工作区不存在")

    session = AgentSession(
        id=session_id,
        workspace_id=workspace_id,
        user_id=user_id,
        title=title,
        status="active",
        meta={},
    )
    try:
        async with db.begin_nested():
            db.add(session)
            await db.flush()
    except IntegrityError:
        existing = await db.get(AgentSession, session_id)
        if existing is not None:
            if existing.user_id != user_id:
                raise ForbiddenError("无权访问该会话") from None
            return existing
        raise
    return session


async def list_sessions(
    db: AsyncSession,
    *,
    user_id: str,
    workspace_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[AgentSession]:
    stmt = select(AgentSession).where(AgentSession.user_id == user_id)
    if workspace_id:
        stmt = stmt.where(AgentSession.workspace_id == workspace_id)
    stmt = stmt.order_by(AgentSession.updated_at.desc()).offset(offset).limit(limit)
    rows = await db.execute(stmt)
    return list(rows.scalars().all())


async def archive_session(db: AsyncSession, session: AgentSession) -> AgentSession:
    session.status = "archived"
    session.updated_at = _now()
    await db.flush()
    return session


# --------------------------------------------------------------------------- #
# Turn
# --------------------------------------------------------------------------- #
async def get_turn(
    db: AsyncSession, turn_id: str, *, for_update: bool = False
) -> AgentTurn | None:
    stmt = select(AgentTurn).where(AgentTurn.id == turn_id)
    if for_update:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_turn_by_idempotency(
    db: AsyncSession, session_id: str, idempotency_key: str
) -> AgentTurn | None:
    stmt = select(AgentTurn).where(
        AgentTurn.session_id == session_id,
        AgentTurn.idempotency_key == idempotency_key,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def list_turns(
    db: AsyncSession,
    *,
    session_id: str,
    limit: int = 50,
    offset: int = 0,
) -> list[AgentTurn]:
    rows = await db.execute(
        select(AgentTurn)
        .where(AgentTurn.session_id == session_id)
        .order_by(AgentTurn.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    return list(rows.scalars().all())


async def transition_turn(db: AsyncSession, turn: AgentTurn, target: TurnStatus) -> None:
    ensure_transition(turn.status, target)
    turn.status = target.value
    await db.flush()


# --------------------------------------------------------------------------- #
# Message
# --------------------------------------------------------------------------- #
async def create_message(
    db: AsyncSession,
    *,
    session_id: str,
    turn_id: str,
    user_id: str,
    role: str,
    content: str,
    sections: dict[str, Any] | None = None,
    citations: list[dict[str, Any]] | None = None,
    safety: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
    message_id: str | None = None,
) -> AgentMessage:
    message = AgentMessage(
        id=message_id or new_id("m"),
        session_id=session_id,
        turn_id=turn_id,
        user_id=user_id,
        role=role,
        content=content,
        sections=sections,
        citations=citations,
        safety=safety,
        meta=meta or {},
    )
    db.add(message)
    await db.flush()
    return message


async def get_message(db: AsyncSession, message_id: str) -> AgentMessage | None:
    return await db.get(AgentMessage, message_id)


async def list_messages(
    db: AsyncSession,
    *,
    session_id: str,
    limit: int = 100,
    offset: int = 0,
) -> list[AgentMessage]:
    rows = await db.execute(
        select(AgentMessage)
        .where(AgentMessage.session_id == session_id)
        .order_by(AgentMessage.created_at.asc(), AgentMessage.id.asc())
        .offset(offset)
        .limit(limit)
    )
    return list(rows.scalars().all())


async def get_history(
    db: AsyncSession,
    session_id: str,
    *,
    exclude_turn_id: str | None = None,
    limit: int = 6,
) -> list[dict[str, str]]:
    """取最近若干条 user/assistant 消息，按时间正序返回。"""
    stmt = select(AgentMessage).where(
        AgentMessage.session_id == session_id,
        AgentMessage.role.in_(("user", "assistant")),
    )
    if exclude_turn_id:
        stmt = stmt.where(AgentMessage.turn_id != exclude_turn_id)
    stmt = stmt.order_by(AgentMessage.created_at.desc(), AgentMessage.id.desc()).limit(limit)
    rows = list((await db.execute(stmt)).scalars().all())
    rows.reverse()
    return [{"role": row.role, "content": row.content} for row in rows]


# --------------------------------------------------------------------------- #
# TurnEvent
# --------------------------------------------------------------------------- #
async def next_event_seq(db: AsyncSession, turn_id: str) -> int:
    res = await db.execute(
        select(func.coalesce(func.max(TurnEvent.seq), 0)).where(TurnEvent.turn_id == turn_id)
    )
    return int(res.scalar_one()) + 1


async def append_event(
    db: AsyncSession,
    *,
    turn_id: str,
    event_type: TurnEventType | str,
    payload: dict[str, Any] | None = None,
    seq: int | None = None,
) -> TurnEvent:
    if seq is None:
        seq = await next_event_seq(db, turn_id)
    event = TurnEvent(
        turn_id=turn_id,
        seq=seq,
        event_type=_event_name(event_type),
        payload=payload or {},
    )
    db.add(event)
    # autoflush=False，显式 flush 保证同一事务内后续 next_event_seq 能读到
    await db.flush()
    return event


async def list_events(
    db: AsyncSession,
    turn_id: str,
    *,
    after_seq: int = 0,
    limit: int = 500,
) -> list[TurnEvent]:
    rows = await db.execute(
        select(TurnEvent)
        .where(TurnEvent.turn_id == turn_id, TurnEvent.seq > after_seq)
        .order_by(TurnEvent.seq.asc())
        .limit(limit)
    )
    return list(rows.scalars().all())


async def max_event_seq(db: AsyncSession, turn_id: str) -> int:
    res = await db.execute(
        select(func.coalesce(func.max(TurnEvent.seq), 0)).where(TurnEvent.turn_id == turn_id)
    )
    return int(res.scalar_one())


# --------------------------------------------------------------------------- #
# Checkpoint
# --------------------------------------------------------------------------- #
async def save_checkpoint(
    db: AsyncSession,
    *,
    turn_id: str,
    session_id: str,
    step: str,
    state: dict[str, Any],
) -> TurnCheckpoint:
    checkpoint = TurnCheckpoint(
        id=new_id("ck"),
        turn_id=turn_id,
        session_id=session_id,
        step=step,
        state=state,
    )
    db.add(checkpoint)
    await db.flush()
    return checkpoint


async def latest_checkpoint(db: AsyncSession, turn_id: str) -> TurnCheckpoint | None:
    stmt = (
        select(TurnCheckpoint)
        .where(TurnCheckpoint.turn_id == turn_id)
        .order_by(TurnCheckpoint.created_at.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def list_checkpoints(db: AsyncSession, turn_id: str) -> list[TurnCheckpoint]:
    rows = await db.execute(
        select(TurnCheckpoint)
        .where(TurnCheckpoint.turn_id == turn_id)
        .order_by(TurnCheckpoint.created_at.asc())
    )
    return list(rows.scalars().all())


# --------------------------------------------------------------------------- #
# ToolCall
# --------------------------------------------------------------------------- #
async def get_tool_call_by_key(
    db: AsyncSession, turn_id: str, idempotency_key: str
) -> AgentToolCall | None:
    stmt = select(AgentToolCall).where(
        AgentToolCall.turn_id == turn_id,
        AgentToolCall.idempotency_key == idempotency_key,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def create_tool_call(
    db: AsyncSession,
    *,
    turn_id: str,
    session_id: str,
    tool_name: str,
    provider: str = "builtin",
    request: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> AgentToolCall:
    tool_call = AgentToolCall(
        id=new_id("tc"),
        turn_id=turn_id,
        session_id=session_id,
        tool_name=tool_name,
        provider=provider,
        request=request or {},
        status="pending",
        idempotency_key=idempotency_key,
    )
    db.add(tool_call)
    await db.flush()
    return tool_call


async def finish_tool_call(
    db: AsyncSession,
    tool_call: AgentToolCall,
    *,
    status: str,
    response: dict[str, Any] | None = None,
    error: str | None = None,
    latency_ms: int | None = None,
) -> AgentToolCall:
    now = _now()
    tool_call.status = status
    tool_call.response = response
    tool_call.error = error
    tool_call.latency_ms = latency_ms
    tool_call.finished_at = now
    await db.flush()
    return tool_call


async def list_tool_calls(db: AsyncSession, turn_id: str) -> list[AgentToolCall]:
    rows = await db.execute(
        select(AgentToolCall)
        .where(AgentToolCall.turn_id == turn_id)
        .order_by(AgentToolCall.created_at.asc())
    )
    return list(rows.scalars().all())


# --------------------------------------------------------------------------- #
# Artifact
# --------------------------------------------------------------------------- #
async def create_artifact(
    db: AsyncSession,
    *,
    turn_id: str,
    session_id: str,
    kind: str,
    name: str = "",
    content: str = "",
    mime_type: str = "text/plain",
    meta: dict[str, Any] | None = None,
) -> AgentArtifact:
    artifact = AgentArtifact(
        id=new_id("a"),
        turn_id=turn_id,
        session_id=session_id,
        kind=kind,
        name=name,
        content=content,
        mime_type=mime_type,
        meta=meta or {},
    )
    db.add(artifact)
    await db.flush()
    return artifact


async def list_artifacts(db: AsyncSession, turn_id: str) -> list[AgentArtifact]:
    rows = await db.execute(
        select(AgentArtifact)
        .where(AgentArtifact.turn_id == turn_id)
        .order_by(AgentArtifact.created_at.asc())
    )
    return list(rows.scalars().all())


__all__ = [
    "append_event",
    "archive_session",
    "canonical_hash",
    "create_artifact",
    "create_message",
    "create_session",
    "create_tool_call",
    "create_workspace",
    "ensure_default_workspace",
    "finish_tool_call",
    "get_history",
    "get_message",
    "get_or_create_session",
    "get_session",
    "get_tool_call_by_key",
    "get_turn",
    "get_turn_by_idempotency",
    "get_workspace",
    "latest_checkpoint",
    "list_artifacts",
    "list_checkpoints",
    "list_events",
    "list_messages",
    "list_sessions",
    "list_tool_calls",
    "list_turns",
    "list_workspaces",
    "max_event_seq",
    "next_event_seq",
    "save_checkpoint",
    "transition_turn",
]
