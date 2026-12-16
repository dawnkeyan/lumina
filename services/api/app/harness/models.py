"""Agent Harness 持久化模型（与业务场景无关的通用运行态）。

设计要点：
- Workspace → Session → Turn → Message / ToolCall / Artifact 的层级建模
- Turn 是执行态的唯一单位，状态机流转受 state_machine 约束
- turn_events 是 append-only 事件日志：支撑 SSE 实时推送与 Last-Event-ID 重放
- turn_checkpoints 保存每个节点后的状态快照：支撑失败重试与断点恢复
- 所有主键为带前缀的短 ID（w_/s_/t_/m_/tc_/a_），与既有表风格一致
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base, TZDateTime, _now


class AgentWorkspace(Base):
    """工作区：一个用户/组织隔离的会话与配置容器。"""

    __tablename__ = "agent_workspaces"
    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_agent_workspaces_owner_name"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="default")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, onupdate=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return f"<AgentWorkspace id={self.id!r} name={self.name!r}>"


class AgentSession(Base):
    """会话：多轮对话的容器，挂在 Workspace 下。"""

    __tablename__ = "agent_sessions"
    __table_args__ = (
        Index("idx_agent_sessions_workspace_time", "workspace_id", "updated_at"),
        Index("idx_agent_sessions_user_time", "user_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str | None] = mapped_column(String(200))
    # active | archived
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, onupdate=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return f"<AgentSession id={self.id!r} turns={self.turn_count}>"


class AgentTurn(Base):
    """Turn：一次完整的「输入 → 编排执行 → 输出」单元。"""

    __tablename__ = "agent_turns"
    __table_args__ = (
        Index(
            "uq_agent_turns_idempotency",
            "session_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index("idx_agent_turns_session_time", "session_id", "created_at"),
        Index("idx_agent_turns_status_time", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)

    # pending|running|waiting_tool|waiting_human|succeeded|failed|cancelled|timed_out
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    # sync | async | stream
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="sync")

    input: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    parent_turn_id: Mapped[str | None] = mapped_column(String(64))
    retry_of: Mapped[str | None] = mapped_column(String(64))

    deadline_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime)
    started_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime)
    finished_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    current_step: Mapped[str | None] = mapped_column(String(64))

    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, onupdate=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return f"<AgentTurn id={self.id!r} status={self.status!r}>"


class AgentMessage(Base):
    """Turn 内产生的消息（用户输入 / 助手回复 / 工具结果）。"""

    __tablename__ = "agent_messages"
    __table_args__ = (
        Index("idx_agent_messages_session_time", "session_id", "created_at"),
        Index("idx_agent_messages_turn", "turn_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_turns.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sections: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    citations: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    safety: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return f"<AgentMessage id={self.id!r} role={self.role!r}>"


class AgentToolCall(Base):
    """工具调用记录（内置工具与远程 MCP 工具统一建模）。"""

    __tablename__ = "agent_tool_calls"
    __table_args__ = (
        Index("idx_agent_tool_calls_turn", "turn_id", "created_at"),
        Index(
            "uq_agent_tool_calls_idempotency",
            "turn_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    turn_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_turns.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="builtin")
    request: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # pending|running|succeeded|failed|timed_out
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime)
    finished_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime)

    def __repr__(self) -> str:
        return f"<AgentToolCall id={self.id!r} tool={self.tool_name!r} status={self.status!r}>"


class AgentArtifact(Base):
    """结构化产物（回答、微行动计划、相似案例、人工审核结论等）。"""

    __tablename__ = "agent_artifacts"
    __table_args__ = (Index("idx_agent_artifacts_turn", "turn_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    turn_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_turns.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False, default="text/plain")
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return f"<AgentArtifact id={self.id!r} kind={self.kind!r}>"


class TurnEvent(Base):
    """append-only Turn 事件日志（事件溯源的唯一事实来源）。"""

    __tablename__ = "turn_events"
    __table_args__ = (
        UniqueConstraint("turn_id", "seq", name="uq_turn_events_turn_seq"),
        Index("idx_turn_events_turn_seq", "turn_id", "seq"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    turn_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_turns.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return f"<TurnEvent turn={self.turn_id!r} seq={self.seq} type={self.event_type!r}>"


class TurnCheckpoint(Base):
    """节点级状态快照：断点恢复与失败重试的依据。"""

    __tablename__ = "turn_checkpoints"
    __table_args__ = (Index("idx_turn_checkpoints_turn", "turn_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    turn_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_turns.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    step: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return f"<TurnCheckpoint turn={self.turn_id!r} step={self.step!r}>"
