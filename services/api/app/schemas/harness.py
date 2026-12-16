"""Agent Harness 的 Pydantic 契约。"""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TurnMode = Literal["sync", "async", "stream"]


# --------------------------------------------------------------------------- #
# 输入
# --------------------------------------------------------------------------- #
class WorkspaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="default", min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    config: dict[str, Any] = Field(default_factory=dict)


class SessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, min_length=1, max_length=64)
    title: str | None = Field(default=None, max_length=200)
    meta: dict[str, Any] = Field(default_factory=dict)


class TurnContextIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    emotion_window_days: int = Field(default=7, ge=1, le=90)
    include_profile: bool = True


class TurnCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    mode: TurnMode = "sync"
    context: TurnContextIn = Field(default_factory=TurnContextIn)
    tool_id: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, max_length=128)
    timeout_seconds: int | None = Field(default=None, ge=1, le=600)
    max_retries: int = Field(default=2, ge=0, le=5)
    parent_turn_id: str | None = Field(default=None, max_length=64)
    workflow: str = Field(default="coach", max_length=64)
    metadata: dict[str, Any] = Field(default_factory=dict)
    auto_commit_action: bool = False
    force_hitl: bool = False

    @field_validator("message")
    @classmethod
    def _strip_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message 不能为空")
        return value


class TurnRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: TurnMode = "sync"
    timeout_seconds: int | None = Field(default=None, ge=1, le=600)
    input_patch: dict[str, Any] | None = None


class TurnResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: TurnMode | None = None
    timeout_seconds: int | None = Field(default=None, ge=1, le=600)
    input_patch: dict[str, Any] | None = None


class HumanDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=2000)
    mode: TurnMode = "sync"
    timeout_seconds: int | None = Field(default=None, ge=1, le=600)


# --------------------------------------------------------------------------- #
# 输出
# --------------------------------------------------------------------------- #
class WorkspaceOut(BaseModel):
    id: str
    owner_id: str
    name: str
    description: str
    config: dict[str, Any]
    created_at: dt.datetime
    updated_at: dt.datetime


class SessionOut(BaseModel):
    id: str
    workspace_id: str
    user_id: str
    title: str | None
    status: str
    meta: dict[str, Any]
    turn_count: int
    created_at: dt.datetime
    updated_at: dt.datetime


class TurnOut(BaseModel):
    id: str
    session_id: str
    workspace_id: str
    user_id: str
    status: str
    mode: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    error: dict[str, Any] | None
    idempotency_key: str | None
    parent_turn_id: str | None
    retry_of: str | None
    current_step: str | None
    retry_count: int
    max_retries: int
    cancel_requested: bool
    deadline_at: dt.datetime | None
    started_at: dt.datetime | None
    finished_at: dt.datetime | None
    created_at: dt.datetime
    updated_at: dt.datetime


class MessageOut(BaseModel):
    id: str
    session_id: str
    turn_id: str
    user_id: str
    role: str
    content: str
    sections: dict[str, Any] | None
    citations: list[dict[str, Any]] | None
    safety: dict[str, Any] | None
    meta: dict[str, Any]
    created_at: dt.datetime


class ToolCallOut(BaseModel):
    id: str
    turn_id: str
    session_id: str
    tool_name: str
    provider: str
    request: dict[str, Any]
    response: dict[str, Any] | None
    status: str
    error: str | None
    attempt: int
    latency_ms: int | None
    idempotency_key: str | None
    created_at: dt.datetime
    started_at: dt.datetime | None
    finished_at: dt.datetime | None


class ArtifactOut(BaseModel):
    id: str
    turn_id: str
    session_id: str
    kind: str
    name: str
    content: str
    mime_type: str
    meta: dict[str, Any]
    created_at: dt.datetime


class EventOut(BaseModel):
    seq: int
    event_type: str
    payload: dict[str, Any]
    created_at: dt.datetime


class EventListOut(BaseModel):
    turn_id: str
    items: list[EventOut]
    last_seq: int


# --------------------------------------------------------------------------- #
# 转换器
# --------------------------------------------------------------------------- #
def workspace_to_out(ws: Any) -> WorkspaceOut:
    return WorkspaceOut(
        id=ws.id,
        owner_id=ws.owner_id,
        name=ws.name,
        description=ws.description,
        config=ws.config or {},
        created_at=ws.created_at,
        updated_at=ws.updated_at,
    )


def session_to_out(session: Any) -> SessionOut:
    return SessionOut(
        id=session.id,
        workspace_id=session.workspace_id,
        user_id=session.user_id,
        title=session.title,
        status=session.status,
        meta=session.meta or {},
        turn_count=session.turn_count,
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


def turn_to_out(turn: Any) -> TurnOut:
    return TurnOut(
        id=turn.id,
        session_id=turn.session_id,
        workspace_id=turn.workspace_id,
        user_id=turn.user_id,
        status=turn.status,
        mode=turn.mode,
        input=turn.input or {},
        output=turn.output,
        error=turn.error,
        idempotency_key=turn.idempotency_key,
        parent_turn_id=turn.parent_turn_id,
        retry_of=turn.retry_of,
        current_step=turn.current_step,
        retry_count=turn.retry_count,
        max_retries=turn.max_retries,
        cancel_requested=turn.cancel_requested,
        deadline_at=turn.deadline_at,
        started_at=turn.started_at,
        finished_at=turn.finished_at,
        created_at=turn.created_at,
        updated_at=turn.updated_at,
    )


def message_to_out(message: Any) -> MessageOut:
    return MessageOut(
        id=message.id,
        session_id=message.session_id,
        turn_id=message.turn_id,
        user_id=message.user_id,
        role=message.role,
        content=message.content,
        sections=message.sections,
        citations=message.citations,
        safety=message.safety,
        meta=message.meta or {},
        created_at=message.created_at,
    )


def tool_call_to_out(call: Any) -> ToolCallOut:
    return ToolCallOut(
        id=call.id,
        turn_id=call.turn_id,
        session_id=call.session_id,
        tool_name=call.tool_name,
        provider=call.provider,
        request=call.request or {},
        response=call.response,
        status=call.status,
        error=call.error,
        attempt=call.attempt,
        latency_ms=call.latency_ms,
        idempotency_key=call.idempotency_key,
        created_at=call.created_at,
        started_at=call.started_at,
        finished_at=call.finished_at,
    )


def artifact_to_out(artifact: Any) -> ArtifactOut:
    return ArtifactOut(
        id=artifact.id,
        turn_id=artifact.turn_id,
        session_id=artifact.session_id,
        kind=artifact.kind,
        name=artifact.name,
        content=artifact.content,
        mime_type=artifact.mime_type,
        meta=artifact.meta or {},
        created_at=artifact.created_at,
    )


def event_to_out(event: Any) -> EventOut:
    return EventOut(
        seq=event.seq,
        event_type=event.event_type,
        payload=event.payload or {},
        created_at=event.created_at,
    )
