"""Harness Turn 执行器。

职责：
- Turn 创建：幂等（session_id + idempotency_key 唯一索引）、初始用户消息、初始事件
- 执行：按 Workflow 步骤推进，每步前检查取消/超时，步骤级重试 + 指数退避
- 检查点：每步成功后保存 (next_step, state)，支持失败后断点恢复
- 真流式：通过 contextvar 注入 sink，把 generate 节点的 token 增量写成 message.delta
- 收尾：写 assistant 消息、Artifact、turn.output，并追加终态事件
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import json
import time
from typing import Any

from sqlalchemy import select

from app.core.config import settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.core.logging import get_logger
from app.db.session import session_scope
from app.harness import repository as repo
from app.harness.context import reset_stream_sink, set_stream_sink
from app.harness.errors import PauseTurn, TurnCancelledError, TurnTimedOutError
from app.harness.events import EventEmitter
from app.harness.ids import new_id
from app.harness.models import AgentSession, AgentTurn, TurnCheckpoint
from app.harness.state_machine import (
    RESUMABLE_STATUSES,
    TERMINAL_STATUSES,
    TurnEventType,
    TurnStatus,
    ensure_transition,
)
from app.harness.workflow import Workflow, WorkflowContext, get_workflow

logger = get_logger(__name__)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _jsonable(value: Any) -> Any:
    """把状态转成可写入 JSONB 的纯数据结构。"""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class TaskRegistry:
    """本进程内正在执行的 Turn 任务登记表（用于取消）。"""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    def register(self, turn_id: str, task: asyncio.Task[Any] | None) -> None:
        if task is not None:
            self._tasks[turn_id] = task

    def unregister(self, turn_id: str, task: asyncio.Task[Any] | None = None) -> None:
        current = self._tasks.get(turn_id)
        if current is not None and (task is None or current is task):
            self._tasks.pop(turn_id, None)

    def cancel(self, turn_id: str) -> bool:
        task = self._tasks.get(turn_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def is_running(self, turn_id: str) -> bool:
        task = self._tasks.get(turn_id)
        return task is not None and not task.done()


class TurnRunner:
    def __init__(self, registry: TaskRegistry) -> None:
        self.registry = registry

    # ------------------------------------------------------------------ #
    # 创建 / 重试 / 恢复
    # ------------------------------------------------------------------ #
    async def create_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        payload: dict[str, Any],
        mode: str = "sync",
        idempotency_key: str | None = None,
        parent_turn_id: str | None = None,
        retry_of: str | None = None,
        timeout_seconds: int | None = None,
        max_retries: int | None = None,
        checkpoint: TurnCheckpoint | None = None,
    ) -> tuple[AgentTurn, bool]:
        """创建 Turn，返回 (turn, created)。幂等命中时 created=False。"""
        request_hash = repo.canonical_hash(
            {
                "session_id": session_id,
                "user_id": user_id,
                "mode": mode,
                "payload": payload,
            }
        )

        if idempotency_key:
            async with session_scope() as db:
                existing = await repo.get_turn_by_idempotency(db, session_id, idempotency_key)
                if existing is not None:
                    return self._check_idempotency(existing, request_hash), False

        try:
            async with session_scope() as db:
                session_row = await repo.get_session(db, session_id)
                if session_row is None:
                    raise NotFoundError("会话不存在")
                if session_row.user_id != user_id:
                    raise ForbiddenError("无权访问该会话")

                now = _now()
                deadline = now + dt.timedelta(
                    seconds=timeout_seconds or settings.harness_default_timeout_seconds
                )
                retries = (
                    max_retries
                    if max_retries is not None
                    else settings.harness_max_retries
                )
                turn = AgentTurn(
                    id=new_id("t"),
                    session_id=session_id,
                    workspace_id=session_row.workspace_id,
                    user_id=user_id,
                    status=TurnStatus.PENDING.value,
                    mode=mode,
                    input=_jsonable(payload),
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    parent_turn_id=parent_turn_id,
                    retry_of=retry_of,
                    deadline_at=deadline,
                    max_retries=retries,
                    current_step=checkpoint.step if checkpoint is not None else None,
                )
                db.add(turn)
                await db.flush()

                user_message = await repo.create_message(
                    db,
                    session_id=session_id,
                    turn_id=turn.id,
                    user_id=user_id,
                    role="user",
                    content=str(payload.get("message") or ""),
                )

                seq = 1
                await repo.append_event(
                    db,
                    turn_id=turn.id,
                    seq=seq,
                    event_type=TurnEventType.TURN_CREATED,
                    payload={
                        "turn_id": turn.id,
                        "session_id": session_id,
                        "mode": mode,
                        "retry_of": retry_of,
                        "parent_turn_id": parent_turn_id,
                    },
                )
                seq += 1
                await repo.append_event(
                    db,
                    turn_id=turn.id,
                    seq=seq,
                    event_type=TurnEventType.MESSAGE_USER,
                    payload={"message_id": user_message.id, "content": user_message.content},
                )
                seq += 1
                if checkpoint is not None:
                    db.add(
                        TurnCheckpoint(
                            id=new_id("ck"),
                            turn_id=turn.id,
                            session_id=session_id,
                            step=checkpoint.step,
                            state=_jsonable(checkpoint.state),
                        )
                    )
                    await repo.append_event(
                        db,
                        turn_id=turn.id,
                        seq=seq,
                        event_type=TurnEventType.TURN_RESUMED,
                        payload={"step": checkpoint.step, "from_turn": retry_of},
                    )
                session_row.updated_at = now
                return turn, True
        except Exception as exc:
            from sqlalchemy.exc import IntegrityError

            if isinstance(exc, IntegrityError) and idempotency_key:
                async with session_scope() as db:
                    existing = await repo.get_turn_by_idempotency(db, session_id, idempotency_key)
                    if existing is not None:
                        return self._check_idempotency(existing, request_hash), False
                raise ConflictError("Turn 创建冲突，请重试") from exc
            raise

    @staticmethod
    def _check_idempotency(existing: AgentTurn, request_hash: str) -> AgentTurn:
        if existing.request_hash and existing.request_hash != request_hash:
            raise ConflictError("幂等键冲突：相同 Idempotency-Key 对应了不同的请求内容")
        return existing

    async def retry_turn(
        self,
        turn_id: str,
        *,
        user_id: str | None = None,
        mode: str | None = None,
        timeout_seconds: int | None = None,
        input_patch: dict[str, Any] | None = None,
    ) -> tuple[AgentTurn, bool]:
        """基于原 Turn 创建重试 Turn；若有检查点则从断点继续。"""
        async with session_scope() as db:
            original = await repo.get_turn(db, turn_id)
            if original is None:
                raise NotFoundError("Turn 不存在")
            if user_id is not None and original.user_id != user_id:
                raise ForbiddenError("无权访问该 Turn")
            checkpoint = await repo.latest_checkpoint(db, turn_id)
            payload = dict(original.input or {})
            if input_patch:
                payload.update(input_patch)
            payload["retry_of"] = original.id
            return await self.create_turn(
                session_id=original.session_id,
                user_id=original.user_id,
                payload=payload,
                mode=mode or (original.mode if original.mode != "stream" else "sync"),
                parent_turn_id=original.parent_turn_id,
                retry_of=original.id,
                timeout_seconds=timeout_seconds,
                max_retries=original.max_retries,
                checkpoint=checkpoint,
            )

    async def resume_turn(
        self,
        turn_id: str,
        *,
        user_id: str | None = None,
        mode: str | None = None,
        timeout_seconds: int | None = None,
        input_patch: dict[str, Any] | None = None,
    ) -> AgentTurn:
        """重置可恢复状态并合并输入补丁（真正执行由 execute(resume=True) 认领）。"""
        async with session_scope() as db:
            turn = await repo.get_turn(db, turn_id, for_update=True)
            if turn is None:
                raise NotFoundError("Turn 不存在")
            if user_id is not None and turn.user_id != user_id:
                raise ForbiddenError("无权访问该 Turn")
            status = TurnStatus(turn.status)
            if status not in RESUMABLE_STATUSES:
                raise ConflictError(f"Turn 当前状态为 {turn.status}，不可恢复")
            if input_patch:
                merged = dict(turn.input or {})
                merged.update(input_patch)
                turn.input = _jsonable(merged)
            if mode:
                turn.mode = mode
            if timeout_seconds:
                turn.deadline_at = _now() + dt.timedelta(seconds=timeout_seconds)
            await db.flush()
            return turn

    # ------------------------------------------------------------------ #
    # 查询 / 取消
    # ------------------------------------------------------------------ #
    async def get_turn(self, turn_id: str) -> AgentTurn:
        async with session_scope() as db:
            turn = await repo.get_turn(db, turn_id)
            if turn is None:
                raise NotFoundError("Turn 不存在")
            return turn

    async def request_cancel(self, turn_id: str, *, user_id: str | None = None) -> AgentTurn:
        local_cancelled = False
        async with session_scope() as db:
            turn = await repo.get_turn(db, turn_id, for_update=True)
            if turn is None:
                raise NotFoundError("Turn 不存在")
            if user_id is not None and turn.user_id != user_id:
                raise ForbiddenError("无权访问该 Turn")
            status = TurnStatus(turn.status)
            if status in TERMINAL_STATUSES:
                return turn
            turn.cancel_requested = True
            await db.flush()
            status_value = turn.status

        if status_value in {
            TurnStatus.RUNNING.value,
            TurnStatus.WAITING_TOOL.value,
            TurnStatus.WAITING_HUMAN.value,
        }:
            local_cancelled = self.registry.cancel(turn_id)

        if not local_cancelled:
            # 没有本进程任务在跑（排队中 / 挂起 / 进程重启遗留），直接收敛为取消态
            await self._finalize_status(
                turn_id,
                TurnStatus.CANCELLED,
                error={"code": "TURN_CANCELLED", "message": "任务已取消"},
            )
        else:
            # 给 runner 的取消清理留一点时间，返回时状态通常已是 cancelled
            for _ in range(20):
                await asyncio.sleep(0.05)
                current = await self.get_turn(turn_id)
                if TurnStatus(current.status) in TERMINAL_STATUSES:
                    return current
        return await self.get_turn(turn_id)

    # ------------------------------------------------------------------ #
    # 执行主流程
    # ------------------------------------------------------------------ #
    async def execute(
        self,
        turn_id: str,
        *,
        resume: bool = False,
        timeout_seconds: int | None = None,
    ) -> None:
        task = asyncio.current_task()
        self.registry.register(turn_id, task)
        try:
            await self._execute(turn_id, resume=resume, timeout_seconds=timeout_seconds)
        except asyncio.CancelledError:
            await self._finalize_status(
                turn_id,
                TurnStatus.CANCELLED,
                error={"code": "TURN_CANCELLED", "message": "任务已取消"},
            )
            if task is not None:
                task.uncancel()
            logger.info("turn_cancelled", turn_id=turn_id)
        finally:
            self.registry.unregister(turn_id, task)

    async def _execute(
        self,
        turn_id: str,
        *,
        resume: bool = False,
        timeout_seconds: int | None = None,
    ) -> None:
        claim = await self._claim(turn_id, resume=resume, timeout_seconds=timeout_seconds)
        if claim is None:
            return
        payload, session_id, workspace_id, user_id, max_retries, _deadline_at = claim

        emitter = EventEmitter(turn_id)
        await emitter.emit(
            TurnEventType.TURN_RESUMED if resume else TurnEventType.TURN_STARTED,
            {"turn_id": turn_id, "session_id": session_id},
        )

        try:
            workflow: Workflow = get_workflow(str(payload.get("workflow") or "coach"))
        except Exception as exc:
            await self._finalize_status(
                turn_id,
                TurnStatus.FAILED,
                error={"code": "WORKFLOW_ERROR", "message": str(exc)},
            )
            return

        ctx = WorkflowContext(
            turn_id=turn_id,
            session_id=session_id,
            workspace_id=workspace_id,
            user_id=user_id,
            input=payload,
            emit=emitter.emit,
        )

        snapshot = await self._latest_checkpoint(turn_id)
        if snapshot is not None:
            state: dict[str, Any] = copy.deepcopy(snapshot.state)
            step: str | None = snapshot.step
        else:
            try:
                state = await workflow.initial_state(ctx)
            except Exception as exc:
                logger.exception("turn_initial_state_failed", turn_id=turn_id)
                await self._finalize_status(
                    turn_id,
                    TurnStatus.FAILED,
                    error={
                        "code": "INITIAL_STATE_FAILED",
                        "message": str(exc),
                        "detail": type(exc).__name__,
                    },
                )
                return
            step = workflow.first_step(state)

        while step is not None:
            control = await self._check_control(turn_id)
            if control is None:
                return
            cancel_requested, deadline = control
            if cancel_requested:
                await self._finalize_status(
                    turn_id,
                    TurnStatus.CANCELLED,
                    error={"code": "TURN_CANCELLED", "message": "任务已取消", "step": step},
                )
                return
            now = _now()
            if deadline is not None and now >= deadline:
                await self._finalize_status(
                    turn_id,
                    TurnStatus.TIMED_OUT,
                    error={"code": "TURN_TIMED_OUT", "message": "任务执行超时", "step": step},
                )
                return

            state_before = copy.deepcopy(state)
            await emitter.emit(TurnEventType.STEP_STARTED, {"step": step})
            started = time.perf_counter()
            attempt = 0
            paused = False

            while True:
                try:
                    remaining = (
                        None
                        if deadline is None
                        else max(0.001, (deadline - _now()).total_seconds())
                    )
                    state = await self._run_step(
                        workflow,
                        step,
                        copy.deepcopy(state_before),
                        ctx,
                        emitter,
                        time_limit=remaining,
                    )
                    break
                except asyncio.CancelledError:
                    raise
                except PauseTurn as exc:
                    await self._finalize_paused(
                        turn_id, session_id, step, state_before, exc, emitter
                    )
                    paused = True
                    break
                except TimeoutError:
                    await self._finalize_status(
                        turn_id,
                        TurnStatus.TIMED_OUT,
                        error={"code": "TURN_TIMED_OUT", "message": "任务执行超时", "step": step},
                    )
                    return
                except (TurnCancelledError, TurnTimedOutError) as exc:
                    target = (
                        TurnStatus.CANCELLED
                        if isinstance(exc, TurnCancelledError)
                        else TurnStatus.TIMED_OUT
                    )
                    await self._finalize_status(
                        turn_id,
                        target,
                        error={
                            "code": "TURN_CANCELLED"
                            if target == TurnStatus.CANCELLED
                            else "TURN_TIMED_OUT",
                            "message": str(exc),
                            "step": step,
                        },
                    )
                    return
                except Exception as exc:
                    attempt += 1
                    if attempt > max_retries:
                        logger.error(
                            "turn_step_failed", turn_id=turn_id, step=step, error=str(exc)
                        )
                        await self._finalize_status(
                            turn_id,
                            TurnStatus.FAILED,
                            error={
                                "code": "STEP_FAILED",
                                "message": str(exc),
                                "step": step,
                                "detail": type(exc).__name__,
                            },
                        )
                        return
                    delay = min(0.2 * (2 ** (attempt - 1)), 2.0)
                    await emitter.emit(
                        TurnEventType.STEP_RETRYING,
                        {
                            "step": step,
                            "attempt": attempt,
                            "max_retries": max_retries,
                            "error": str(exc),
                            "delay_seconds": delay,
                        },
                    )
                    await asyncio.sleep(delay)

            if paused:
                return

            duration_ms = int((time.perf_counter() - started) * 1000)
            next_step = workflow.next_step(step, state)

            async with session_scope() as db:
                turn = await repo.get_turn(db, turn_id, for_update=True)
                if turn is None:
                    return
                if turn.status not in {
                    TurnStatus.RUNNING.value,
                    TurnStatus.WAITING_TOOL.value,
                    TurnStatus.WAITING_HUMAN.value,
                }:
                    return
                turn.current_step = next_step
                if next_step is not None:
                    await repo.save_checkpoint(
                        db,
                        turn_id=turn_id,
                        session_id=session_id,
                        step=next_step,
                        state=_jsonable(state),
                    )

            summary: dict[str, Any] = {}
            trace = state.get("trace")
            if isinstance(trace, list) and trace:
                last = trace[-1]
                if isinstance(last, dict) and isinstance(last.get("summary"), dict):
                    summary = last["summary"]
            await emitter.emit(
                TurnEventType.STEP_COMPLETED,
                {
                    "step": step,
                    "next_step": next_step,
                    "duration_ms": duration_ms,
                    "summary": _jsonable(summary),
                },
            )
            if step == "retrieve":
                await emitter.emit(
                    TurnEventType.CITATIONS,
                    {"items": _jsonable(state.get("citations", []))},
                )
            step = next_step

        await self._finalize_success(turn_id, session_id, user_id, workflow, state)

    async def _run_step(
        self,
        workflow: Workflow,
        step: str,
        state: dict[str, Any],
        ctx: WorkflowContext,
        emitter: EventEmitter,
        *,
        time_limit: float | None,
    ) -> dict[str, Any]:
        async def _sink(text: str) -> None:
            if text:
                await emitter.emit(TurnEventType.MESSAGE_DELTA, {"text": text})

        token = set_stream_sink(_sink)
        try:
            limit = (
                time_limit
                if time_limit is not None
                else float(settings.harness_default_timeout_seconds)
            )
            return await asyncio.wait_for(workflow.run_step(step, state, ctx), timeout=limit)
        finally:
            reset_stream_sink(token)

    # ------------------------------------------------------------------ #
    # 状态落库辅助
    # ------------------------------------------------------------------ #
    async def _claim(
        self,
        turn_id: str,
        *,
        resume: bool,
        timeout_seconds: int | None,
    ) -> tuple[dict[str, Any], str, str, str, int, dt.datetime | None] | None:
        async with session_scope() as db:
            turn = await repo.get_turn(db, turn_id, for_update=True)
            if turn is None:
                return None
            status = TurnStatus(turn.status)
            now = _now()
            if status == TurnStatus.PENDING:
                ensure_transition(status, TurnStatus.RUNNING)
                turn.status = TurnStatus.RUNNING.value
                turn.started_at = now
            elif resume and status in RESUMABLE_STATUSES:
                ensure_transition(status, TurnStatus.RUNNING)
                turn.status = TurnStatus.RUNNING.value
                turn.cancel_requested = False
                turn.error = None
                turn.finished_at = None
                if not turn.started_at:
                    turn.started_at = now
                if timeout_seconds:
                    turn.deadline_at = now + dt.timedelta(seconds=timeout_seconds)
                elif turn.deadline_at is None or turn.deadline_at <= now:
                    turn.deadline_at = now + dt.timedelta(
                        seconds=settings.harness_default_timeout_seconds
                    )
            else:
                return None
            return (
                dict(turn.input or {}),
                turn.session_id,
                turn.workspace_id,
                turn.user_id,
                int(turn.max_retries or 0),
                turn.deadline_at,
            )

    async def _check_control(self, turn_id: str) -> tuple[bool, dt.datetime | None] | None:
        async with session_scope() as db:
            row = (
                await db.execute(
                    select(
                        AgentTurn.cancel_requested,
                        AgentTurn.deadline_at,
                        AgentTurn.status,
                    ).where(AgentTurn.id == turn_id)
                )
            ).first()
        if row is None:
            return None
        cancel_requested, deadline, status = row
        if status not in {
            TurnStatus.RUNNING.value,
            TurnStatus.WAITING_TOOL.value,
            TurnStatus.WAITING_HUMAN.value,
        }:
            return None
        return bool(cancel_requested), deadline

    async def _latest_checkpoint(self, turn_id: str) -> TurnCheckpoint | None:
        async with session_scope() as db:
            return await repo.latest_checkpoint(db, turn_id)

    async def _finalize_paused(
        self,
        turn_id: str,
        session_id: str,
        step: str,
        state_before: dict[str, Any],
        exc: PauseTurn,
        emitter: EventEmitter,
    ) -> None:
        target = (
            TurnStatus.WAITING_TOOL
            if exc.status == "waiting_tool"
            else TurnStatus.WAITING_HUMAN
        )
        async with session_scope() as db:
            turn = await repo.get_turn(db, turn_id, for_update=True)
            if turn is None:
                return
            try:
                ensure_transition(turn.status, target)
            except ConflictError:
                return
            turn.status = target.value
            turn.current_step = step
            existing = await repo.latest_checkpoint(db, turn_id)
            if existing is None or existing.step != step:
                await repo.save_checkpoint(
                    db,
                    turn_id=turn_id,
                    session_id=session_id,
                    step=step,
                    state=_jsonable(state_before),
                )

        event_type = (
            TurnEventType.HUMAN_REVIEW_REQUIRED
            if target == TurnStatus.WAITING_HUMAN
            else TurnEventType.TURN_PAUSED
        )
        await emitter.emit(
            event_type,
            {
                "status": target.value,
                "step": step,
                "reason": exc.reason,
                **{k: _jsonable(v) for k, v in (exc.payload or {}).items()},
            },
        )

    async def _finalize_success(
        self,
        turn_id: str,
        session_id: str,
        user_id: str,
        workflow: Workflow,
        state: dict[str, Any],
    ) -> None:
        output = _jsonable(workflow.build_output(state))
        message_id = new_id("m")
        output["message_id"] = message_id
        now = _now()
        content = str(output.get("content") or output.get("answer") or "")

        async with session_scope() as db:
            turn = await repo.get_turn(db, turn_id, for_update=True)
            if turn is None:
                return
            current = TurnStatus(turn.status)
            if current in TERMINAL_STATUSES:
                return
            try:
                ensure_transition(current, TurnStatus.SUCCEEDED)
            except ConflictError:
                return
            turn.status = TurnStatus.SUCCEEDED.value
            turn.output = output
            turn.error = None
            turn.finished_at = now
            turn.current_step = None

            await repo.create_message(
                db,
                session_id=session_id,
                turn_id=turn_id,
                user_id=user_id,
                role="assistant",
                content=content,
                sections=output.get("sections") or {},
                citations=output.get("citations") or [],
                safety=output.get("safety") or {},
                meta=_jsonable(
                    {
                        "intent": output.get("intent"),
                        "prompt_version": output.get("prompt_version"),
                        "usage": output.get("usage", {}),
                        "cost_cny": output.get("cost_cny", 0.0),
                        "trace": output.get("trace", []),
                        "confidence": output.get("confidence"),
                        "confidence_band": output.get("confidence_band"),
                        "tags": output.get("tags", []),
                        "assessment": output.get("assessment", {}),
                        "flag_assignments": output.get("flag_assignments", {}),
                        "similar_cases": [
                            c.get("id") for c in (output.get("similar_cases") or [])
                        ],
                        "hitl": output.get("hitl", {}),
                        "commitment": output.get("commitment", {}),
                        "tool_calls": output.get("tool_calls", []),
                    }
                ),
                message_id=message_id,
            )

            await repo.create_artifact(
                db,
                turn_id=turn_id,
                session_id=session_id,
                kind="coach_answer",
                name="coach_answer.json",
                content=json.dumps(output, ensure_ascii=False),
                mime_type="application/json",
                meta={"prompt_version": output.get("prompt_version")},
            )
            micro_action = str(output.get("micro_action") or "")
            if micro_action:
                await repo.create_artifact(
                    db,
                    turn_id=turn_id,
                    session_id=session_id,
                    kind="micro_action",
                    name="micro_action.txt",
                    content=micro_action,
                    mime_type="text/plain",
                )
            commitment = output.get("commitment") or {}
            if isinstance(commitment, dict) and commitment.get("status") == "created":
                await repo.create_artifact(
                    db,
                    turn_id=turn_id,
                    session_id=session_id,
                    kind="commitment",
                    name="commitment.json",
                    content=json.dumps(commitment, ensure_ascii=False),
                    mime_type="application/json",
                    meta={"tool": "create_commitment", "provider": "mcp"},
                )

            session_row = await db.get(AgentSession, session_id)
            if session_row is not None:
                session_row.turn_count = int(session_row.turn_count or 0) + 1
                session_row.updated_at = now

            await repo.append_event(
                db,
                turn_id=turn_id,
                event_type=TurnEventType.MESSAGE_COMPLETED,
                payload={
                    "message_id": message_id,
                    "content": content,
                    "sections": output.get("sections", {}),
                    "citations": output.get("citations", []),
                    "micro_action": micro_action,
                },
            )
            await repo.append_event(
                db,
                turn_id=turn_id,
                event_type=TurnEventType.TURN_COMPLETED,
                payload={
                    "turn_id": turn_id,
                    "message_id": message_id,
                    "status": TurnStatus.SUCCEEDED.value,
                    "output": output,
                },
            )

    async def _finalize_status(
        self,
        turn_id: str,
        target: TurnStatus,
        *,
        error: dict[str, Any] | None = None,
        output: dict[str, Any] | None = None,
    ) -> None:
        event_type = {
            TurnStatus.CANCELLED: TurnEventType.TURN_CANCELLED,
            TurnStatus.FAILED: TurnEventType.TURN_FAILED,
            TurnStatus.TIMED_OUT: TurnEventType.TURN_TIMED_OUT,
        }.get(target, TurnEventType.TURN_FAILED)
        now = _now()
        async with session_scope() as db:
            turn = await repo.get_turn(db, turn_id, for_update=True)
            if turn is None:
                return
            current = TurnStatus(turn.status)
            if current in TERMINAL_STATUSES:
                return
            try:
                ensure_transition(current, target)
            except ConflictError:
                return
            turn.status = target.value
            turn.error = _jsonable(error) if error is not None else None
            if output is not None:
                turn.output = _jsonable(output)
            turn.finished_at = now
            turn.current_step = None
            await repo.append_event(
                db,
                turn_id=turn_id,
                event_type=event_type,
                payload=_jsonable(
                    {
                        "turn_id": turn_id,
                        "status": target.value,
                        "error": error or {},
                    }
                ),
            )
