"""Turn / ToolCall 状态机与事件类型。

状态流转非法时抛 InvalidTransitionError（409），把「不可能发生的状态跳转」
从运行时静默错误变成可观测的显式冲突。

    pending ──> running ──> succeeded
                   │
                   ├──> waiting_tool ──> running
                   ├──> waiting_human ──> running
                   ├──> failed ──> running   (resume)
                   ├──> cancelled ──> running (resume)
                   └──> timed_out ──> running (resume)
"""

from __future__ import annotations

from enum import StrEnum

from app.core.errors import ConflictError


class InvalidTransitionError(ConflictError):
    code = "INVALID_TURN_TRANSITION"
    message = "非法的状态流转"


class TurnStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_TOOL = "waiting_tool"
    WAITING_HUMAN = "waiting_human"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class ToolCallStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class TurnEventType(StrEnum):
    TURN_CREATED = "turn.created"
    TURN_STARTED = "turn.started"
    TURN_RESUMED = "turn.resumed"
    TURN_PAUSED = "turn.paused"
    TURN_COMPLETED = "turn.completed"
    TURN_FAILED = "turn.failed"
    TURN_CANCELLED = "turn.cancelled"
    TURN_TIMED_OUT = "turn.timed_out"

    STEP_STARTED = "step.started"
    STEP_COMPLETED = "step.completed"
    STEP_RETRYING = "step.retrying"

    MESSAGE_USER = "message.user"
    MESSAGE_DELTA = "message.delta"
    MESSAGE_COMPLETED = "message.completed"
    CITATIONS = "citations"

    TOOL_CALL_STARTED = "tool_call.started"
    TOOL_CALL_COMPLETED = "tool_call.completed"

    HUMAN_REVIEW_REQUIRED = "human.review_required"
    HUMAN_DECISION = "human.decision"

    ARTIFACT_CREATED = "artifact.created"


TERMINAL_STATUSES: frozenset[TurnStatus] = frozenset(
    {
        TurnStatus.SUCCEEDED,
        TurnStatus.FAILED,
        TurnStatus.CANCELLED,
        TurnStatus.TIMED_OUT,
    }
)

# 可通过 resume 接口继续执行的状态（含人工挂起与工具挂起）
RESUMABLE_STATUSES: frozenset[TurnStatus] = frozenset(
    {
        TurnStatus.FAILED,
        TurnStatus.CANCELLED,
        TurnStatus.TIMED_OUT,
        TurnStatus.WAITING_HUMAN,
        TurnStatus.WAITING_TOOL,
    }
)

TERMINAL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        TurnEventType.TURN_COMPLETED.value,
        TurnEventType.TURN_FAILED.value,
        TurnEventType.TURN_CANCELLED.value,
        TurnEventType.TURN_TIMED_OUT.value,
    }
)

PAUSE_EVENT_TYPES: frozenset[str] = frozenset(
    {
        TurnEventType.TURN_PAUSED.value,
        TurnEventType.HUMAN_REVIEW_REQUIRED.value,
    }
)

ALLOWED_TRANSITIONS: dict[TurnStatus, frozenset[TurnStatus]] = {
    TurnStatus.PENDING: frozenset({TurnStatus.RUNNING, TurnStatus.CANCELLED, TurnStatus.FAILED}),
    TurnStatus.RUNNING: frozenset(
        {
            TurnStatus.WAITING_TOOL,
            TurnStatus.WAITING_HUMAN,
            TurnStatus.SUCCEEDED,
            TurnStatus.FAILED,
            TurnStatus.CANCELLED,
            TurnStatus.TIMED_OUT,
        }
    ),
    TurnStatus.WAITING_TOOL: frozenset(
        {
            TurnStatus.RUNNING,
            TurnStatus.FAILED,
            TurnStatus.CANCELLED,
            TurnStatus.TIMED_OUT,
        }
    ),
    TurnStatus.WAITING_HUMAN: frozenset(
        {
            TurnStatus.RUNNING,
            TurnStatus.FAILED,
            TurnStatus.CANCELLED,
            TurnStatus.TIMED_OUT,
        }
    ),
    TurnStatus.SUCCEEDED: frozenset(),
    # 失败/取消/超时后允许通过 resume 重新进入 running
    TurnStatus.FAILED: frozenset({TurnStatus.RUNNING}),
    TurnStatus.CANCELLED: frozenset({TurnStatus.RUNNING}),
    TurnStatus.TIMED_OUT: frozenset({TurnStatus.RUNNING}),
}


def _coerce(status: TurnStatus | str) -> TurnStatus:
    if isinstance(status, TurnStatus):
        return status
    try:
        return TurnStatus(status)
    except ValueError as exc:
        raise InvalidTransitionError(f"未知的 Turn 状态：{status}") from exc


def can_transition(current: TurnStatus | str, target: TurnStatus | str) -> bool:
    src = _coerce(current)
    dst = _coerce(target)
    return dst in ALLOWED_TRANSITIONS.get(src, frozenset())


def ensure_transition(current: TurnStatus | str, target: TurnStatus | str) -> None:
    if not can_transition(current, target):
        raise InvalidTransitionError(
            f"非法的 Turn 状态流转：{current} -> {target}",
            details=[{"from": str(current), "to": str(target)}],
        )


def is_terminal(status: TurnStatus | str) -> bool:
    return _coerce(status) in TERMINAL_STATUSES
