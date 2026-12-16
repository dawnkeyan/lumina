"""情绪教练工作流（业务侧适配 Harness Workflow 协议）。

步骤与 LangGraph 图保持一致：
    entry ──crisis?──> crisis
      └──> retrieve ──> generate ──> guard ──> action ──> reflect
guard 校验失败且未超过重试次数时回环到 retrieve。

差异说明：这里不依赖 LangGraph checkpointer，断点恢复由 Harness 的
TurnCheckpoint 提供（每个步骤后持久化 state + next_step）。
"""

from __future__ import annotations

import datetime as dt
import time
from typing import Any

from app.agents.nodes import (
    action_node,
    crisis_node,
    entry_node,
    generate_node,
    guard_node,
    reflect_node,
    retrieve_node,
)
from app.agents.state import CoachState, Intent, make_initial_state
from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import session_scope
from app.effect import flags as flag_service
from app.effect import hitl as hitl_service
from app.effect.cases import find_similar_cases_for_state
from app.effect.structured import assess_state, confidence_band
from app.harness import repository as repo
from app.harness.errors import PauseTurn
from app.harness.state_machine import TurnEventType
from app.harness.workflow import WorkflowContext
from app.mcp.client import McpBusinessClient, McpToolError
from app.rag.context import build_emotion_context
from app.tools.catalog import get_tool

logger = get_logger(__name__)

MAX_GUARD_RETRY = 1


class CoachWorkflow:
    """Lumina 情绪教练的 Harness 工作流实现。"""

    name = "coach"

    async def initial_state(self, ctx: WorkflowContext) -> dict[str, Any]:
        inp = ctx.input
        query = str(inp.get("message") or "").strip()
        tool_id = str(inp.get("tool_id") or "").strip()
        tool = get_tool(tool_id) if tool_id else None

        context_cfg = inp.get("context") or {}
        window_days = int(context_cfg.get("emotion_window_days") or 7)
        include_profile = bool(context_cfg.get("include_profile", True))
        if tool is not None:
            # 工具声明的上下文需求优先于客户端设置
            if "emotion_window" in tool.requires_context:
                window_days = max(window_days, 7)
            if "profile" in tool.requires_context:
                include_profile = True

        async with session_scope() as db:
            history = await repo.get_history(
                db, ctx.session_id, exclude_turn_id=ctx.turn_id, limit=6
            )
            emotion_context = await _load_emotion_context(db, ctx.user_id, window_days)
            user_profile = await _load_profile(db, ctx.user_id) if include_profile else {}
            flag_assignments = await flag_service.load_assignments_for_turn(
                db, ctx.user_id, ctx.turn_id
            )

        state = make_initial_state(
            user_id=ctx.user_id,
            session_id=ctx.session_id,
            query=query,
            history=history,
            emotion_context=emotion_context,
            user_profile=user_profile,
            tool_id=tool.id if tool is not None else "",
            tool_focus=list(tool.focus) if tool is not None else [],
        )
        state["turn"] = int(inp.get("turn_index") or 0)
        state["flag_assignments"] = flag_assignments
        state["force_hitl"] = bool(inp.get("force_hitl"))
        state["auto_commit_action"] = bool(inp.get("auto_commit_action"))
        return dict(state)

    def first_step(self, state: dict[str, Any]) -> str:  # noqa: ARG002
        return "entry"

    def next_step(self, step: str, state: dict[str, Any]) -> str | None:
        if step == "entry":
            intent = state.get("intent")
            if intent == Intent.CRISIS or str(intent) == "crisis":
                return "crisis"
            assignments = state.get("flag_assignments") or {}
            if str(assignments.get("similar_cases") or "on") == "off":
                return "retrieve"
            return "similar_cases"
        if step == "crisis":
            return None
        if step == "similar_cases":
            return "retrieve"
        if step == "retrieve":
            return "generate"
        if step == "generate":
            return "guard"
        if step == "guard":
            retry = int(state.get("retry_count") or 0)
            flags = int((state.get("usage") or {}).get("guard_flags") or 0)
            if retry < MAX_GUARD_RETRY and flags and state.get("citations"):
                state["retry_count"] = retry + 1
                logger.info("guard_retry_retrieve", retry=retry + 1)
                return "retrieve"
            return "assess"
        if step == "assess":
            return "action"
        if step == "action":
            return "commit_action" if state.get("auto_commit_action") else "reflect"
        if step == "commit_action":
            return "reflect"
        if step == "reflect":
            return None
        raise ValueError(f"未知步骤：{step}")

    async def run_step(
        self, step: str, state: dict[str, Any], ctx: WorkflowContext
    ) -> dict[str, Any]:
        coach_state: CoachState = state  # type: ignore[assignment]
        if step == "entry":
            return dict(await entry_node(coach_state))
        if step == "crisis":
            return dict(await crisis_node(coach_state))
        if step == "similar_cases":
            return await self._similar_cases_step(coach_state)
        if step == "retrieve":
            return dict(await retrieve_node(coach_state))
        if step == "generate":
            return dict(await generate_node(coach_state))
        if step == "guard":
            return dict(await guard_node(coach_state))
        if step == "assess":
            return await self._assess_step(coach_state, ctx)
        if step == "action":
            return dict(await action_node(coach_state))
        if step == "commit_action":
            return await self._commit_action_step(coach_state, ctx)
        if step == "reflect":
            return dict(await reflect_node(coach_state))
        raise ValueError(f"未知步骤：{step}")

    async def _similar_cases_step(self, state: CoachState) -> dict[str, Any]:
        started = time.perf_counter()
        raw_cases = await find_similar_cases_for_state(dict(state))
        cases = [
            {
                "id": case.get("id"),
                "title": case.get("title"),
                "scenario": case.get("scenario"),
                "tags": case.get("tags", []),
                "answer_text": case.get("answer_text", ""),
                "quality_score": case.get("quality_score", 0.0),
                "similarity": case.get("similarity", 0.0),
            }
            for case in raw_cases
        ]
        state["similar_cases"] = cases
        state["trace"] = [
            *(state.get("trace") or []),
            {
                "node": "similar_cases",
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "summary": {
                    "count": len(cases),
                    "ids": [case.get("id") for case in cases],
                },
            },
        ]
        return dict(state)

    async def _assess_step(
        self, state: CoachState, ctx: WorkflowContext
    ) -> dict[str, Any]:
        started = time.perf_counter()
        assessment, meta = await assess_state(dict(state))
        band = confidence_band(assessment.confidence)
        tags = list(assessment.tags)
        state["assessment"] = {**assessment.model_dump(), "provider": meta.get("provider")}
        state["confidence"] = float(assessment.confidence)
        state["confidence_band"] = band

        human = ctx.input.get("human_decision") if isinstance(ctx.input, dict) else None
        if isinstance(human, dict) and human.get("decision"):
            decision = str(human.get("decision"))
            note = str(human.get("note") or "")
            reviewer = str(human.get("reviewer_id") or ctx.user_id)
            async with session_scope() as db:
                await hitl_service.resolve_review(
                    db,
                    turn_id=ctx.turn_id,
                    decision=decision,
                    reviewer_id=reviewer,
                    note=note,
                )
            if decision == "reject":
                self._apply_rejected_fallback(state, note)
                tags.append("hitl_rejected")
                state["hitl"] = {
                    "status": "rejected",
                    "note": note,
                    "reviewer_id": reviewer,
                }
            else:
                tags.append("hitl_approved")
                state["hitl"] = {
                    "status": "approved",
                    "note": note,
                    "reviewer_id": reviewer,
                }
            state["tags"] = _dedupe(tags)
            state["trace"] = [
                *(state.get("trace") or []),
                {
                    "node": "assess",
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                    "summary": {
                        "confidence": state["confidence"],
                        "confidence_band": band,
                        "hitl": state["hitl"]["status"],
                        "provider": meta.get("provider"),
                    },
                },
            ]
            return dict(state)

        guard_flags = int((state.get("usage") or {}).get("guard_flags") or 0)
        assignments = state.get("flag_assignments") or {}
        hitl_on = str(assignments.get("hitl_gate") or "on") != "off"
        risk = assessment.risk_level
        reasons: list[str] = []
        if state.get("force_hitl"):
            reasons.append("force_hitl")
        if risk in ("high", "critical"):
            reasons.append(f"risk_{risk}")
        if guard_flags > 0:
            reasons.append(f"guard_flags:{guard_flags}")
        if hitl_on and band == "low":
            reasons.append(f"low_confidence:{assessment.confidence}")
        if hitl_on and assessment.needs_human_review and not reasons:
            reasons.append("assessment_requires_review")

        state["tags"] = _dedupe(tags)
        if reasons:
            reason = ";".join(reasons)
            async with session_scope() as db:
                review = await hitl_service.create_review(
                    db,
                    turn_id=ctx.turn_id,
                    session_id=ctx.session_id,
                    user_id=ctx.user_id,
                    reason=reason,
                    assessment=assessment,
                )
                review_id = review.id
            raise PauseTurn(
                "waiting_human",
                reason=reason,
                payload={
                    "review_id": review_id,
                    "confidence": assessment.confidence,
                    "confidence_band": band,
                    "risk_level": assessment.risk_level,
                },
            )

        state["hitl"] = {"status": "not_required"}
        state["trace"] = [
            *(state.get("trace") or []),
            {
                "node": "assess",
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "summary": {
                    "confidence": state["confidence"],
                    "confidence_band": band,
                    "hitl": "not_required",
                    "provider": meta.get("provider"),
                },
            },
        ]
        return dict(state)

    @staticmethod
    def _apply_rejected_fallback(state: CoachState, note: str) -> None:
        sections = state.get("sections") or {}
        empathy = str(sections.get("empathy") or "我在听你说。")
        insight = "这条回复需要更谨慎地确认，我们先回到你的感受本身。"
        if note:
            insight = f"{insight}（审核备注：{note[:80]}）"
        evidence = "为了稳妥，这里不给出未经人工确认的具体结论。"
        action = "先用一分钟写下此刻最强烈的一个感受，并告诉我它出现的场景。"
        state["sections"] = {
            "empathy": empathy,
            "insight": insight,
            "evidence": evidence,
            "action": action,
        }
        state["answer"] = (
            f"<共情>{empathy}</共情>\n"
            f"<洞察>{insight}</洞察>\n"
            f"<依据>{evidence}</依据>\n"
            f"<微行动>{action}</微行动>"
        )
        state["micro_action"] = action

    async def _commit_action_step(
        self, state: CoachState, ctx: WorkflowContext
    ) -> dict[str, Any]:
        """调用 Java MCP 业务服务，把微行动落为承诺记录（ToolCall 全链路可追溯）。"""
        started = time.perf_counter()
        action_text = str(
            state.get("micro_action") or (state.get("sections") or {}).get("action") or ""
        ).strip()
        intent = state.get("intent")
        intent_value = intent.value if isinstance(intent, Intent) else str(intent or "")

        if intent_value == Intent.CRISIS.value:
            return self._skip_commit(state, started, "crisis_flow")
        if not action_text:
            return self._skip_commit(state, started, "empty_action")
        if not settings.mcp_business_enabled:
            return self._skip_commit(state, started, "mcp_disabled")

        tool_name = "create_commitment"
        idem_key = f"{ctx.turn_id}:commit_action"
        query = str(state.get("query") or "").strip() or "今日微行动"
        arguments: dict[str, Any] = {
            "userId": ctx.user_id,
            "title": query[:60],
            "actionText": action_text[:900],
            "sessionId": ctx.session_id,
            "turnId": ctx.turn_id,
            "idempotencyKey": idem_key,
        }
        request_payload = {"tool": tool_name, "arguments": arguments}

        tool_call_id = ""
        async with session_scope() as db:
            existing = await repo.get_tool_call_by_key(db, ctx.turn_id, idem_key)
            if existing is not None:
                tool_call_id = existing.id
                if existing.status == "succeeded" and isinstance(existing.response, dict):
                    result = existing.response.get("structuredContent") or {}
                    state["commitment"] = {
                        "status": "created",
                        "commitment": result.get("commitment") or result,
                        "idempotent_replay": True,
                    }
                    state["tool_calls"] = [
                        *(state.get("tool_calls") or []),
                        {
                            "id": existing.id,
                            "name": tool_name,
                            "provider": "mcp",
                            "status": "succeeded",
                            "latency_ms": existing.latency_ms,
                            "idempotency_key": idem_key,
                            "replayed": True,
                        },
                    ]
                    self._record_commit_trace(state, started, "succeeded", "replayed")
                    return dict(state)
                existing.status = "running"
                existing.started_at = dt.datetime.now(dt.UTC)
                existing.attempt = int(existing.attempt or 1) + 1
                existing.error = None
            else:
                tool_call = await repo.create_tool_call(
                    db,
                    turn_id=ctx.turn_id,
                    session_id=ctx.session_id,
                    tool_name=tool_name,
                    provider="mcp",
                    request=request_payload,
                    idempotency_key=idem_key,
                )
                tool_call.status = "running"
                tool_call.started_at = dt.datetime.now(dt.UTC)
                tool_call_id = tool_call.id
            await db.flush()

        await ctx.emit(
            TurnEventType.TOOL_CALL_STARTED,
            {
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "provider": "mcp",
                "request": request_payload,
            },
        )

        call_started = time.perf_counter()
        status = "succeeded"
        error_text: str | None = None
        response: dict[str, Any] = {}
        commitment_payload: dict[str, Any] = {}
        try:
            result = await McpBusinessClient().call_tool(tool_name, arguments)
            raw_commitment = result.get("commitment")
            commitment_payload = raw_commitment if isinstance(raw_commitment, dict) else result
            response = {"structuredContent": result}
            state["commitment"] = {
                "status": "created",
                "commitment": commitment_payload,
                "idempotent_replay": bool(result.get("idempotentReplay")),
            }
        except McpToolError as exc:
            # 外部业务服务异常不阻断主回答，记录失败 ToolCall 供追溯
            status = "failed"
            error_text = str(exc)
            response = {"error": {"code": exc.code, "message": error_text}}
            state["commitment"] = {"status": "failed", "code": exc.code, "error": error_text}
            logger.warning(
                "commit_action_failed",
                turn_id=ctx.turn_id,
                code=exc.code,
                error=error_text,
            )
        latency_ms = int((time.perf_counter() - call_started) * 1000)

        async with session_scope() as db:
            current = await repo.get_tool_call_by_key(db, ctx.turn_id, idem_key)
            if current is not None:
                await repo.finish_tool_call(
                    db,
                    current,
                    status=status,
                    response=response,
                    error=error_text,
                    latency_ms=latency_ms,
                )

        await ctx.emit(
            TurnEventType.TOOL_CALL_COMPLETED,
            {
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "provider": "mcp",
                "status": status,
                "latency_ms": latency_ms,
                "error": error_text,
                "response": response,
            },
        )
        state["tool_calls"] = [
            *(state.get("tool_calls") or []),
            {
                "id": tool_call_id,
                "name": tool_name,
                "provider": "mcp",
                "status": status,
                "latency_ms": latency_ms,
                "idempotency_key": idem_key,
            },
        ]
        self._record_commit_trace(
            state, started, status, str(commitment_payload.get("id") or "")
        )
        return dict(state)

    @staticmethod
    def _skip_commit(state: CoachState, started: float, reason: str) -> dict[str, Any]:
        state["commitment"] = {"status": "skipped", "reason": reason}
        CoachWorkflow._record_commit_trace(state, started, "skipped", reason)
        return dict(state)

    @staticmethod
    def _record_commit_trace(
        state: CoachState, started: float, status: str, detail: str
    ) -> None:
        state["trace"] = [
            *(state.get("trace") or []),
            {
                "node": "commit_action",
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "summary": {"status": status, "detail": detail},
            },
        ]

    def build_output(self, state: dict[str, Any]) -> dict[str, Any]:
        intent = state.get("intent")
        intent_value = intent.value if isinstance(intent, Intent) else str(intent or "")
        similar_cases = [
            {
                "id": case.get("id"),
                "title": case.get("title"),
                "scenario": case.get("scenario"),
                "similarity": case.get("similarity"),
            }
            for case in (state.get("similar_cases") or [])
        ]
        return {
            "content": state.get("answer", ""),
            "answer": state.get("answer", ""),
            "sections": state.get("sections", {}),
            "citations": state.get("citations", []),
            "micro_action": state.get("micro_action", ""),
            "intent": intent_value,
            "safety": state.get("safety", {}),
            "usage": state.get("usage", {}),
            "cost_cny": state.get("cost_cny", 0.0),
            "prompt_version": state.get("prompt_version", ""),
            "trace": state.get("trace", []),
            "search_diagnostics": state.get("search_diagnostics", {}),
            "assessment": state.get("assessment", {}),
            "confidence": state.get("confidence", 0.0),
            "confidence_band": state.get("confidence_band", ""),
            "tags": state.get("tags", []),
            "similar_cases": similar_cases,
            "hitl": state.get("hitl", {}),
            "flag_assignments": state.get("flag_assignments", {}),
            "auto_commit_action": state.get("auto_commit_action", False),
            "commitment": state.get("commitment", {}),
            "tool_calls": state.get("tool_calls", []),
        }


# --------------------------------------------------------------------------- #
# 数据加载（与 ChatService 保持同源语义）
# --------------------------------------------------------------------------- #
async def _load_emotion_context(db: Any, user_id: str, days: int) -> dict[str, Any]:
    from sqlalchemy import text

    rows = (
        (
            await db.execute(
                text(
                    """
                    SELECT emotion, intensity, tags, occurred_at
                    FROM journal_entries
                    WHERE user_id = :uid
                      AND occurred_at >= now() - (:days || ' days')::interval
                    ORDER BY occurred_at DESC
                    LIMIT 50
                    """
                ),
                {"uid": user_id, "days": days},
            )
        )
        .mappings()
        .all()
    )
    entries = [dict(r) for r in rows]
    context: dict[str, Any] = {
        "days": days,
        "entry_count": len(entries),
        "text": build_emotion_context(entries=entries, days=days),
    }
    if entries:
        intensities = [e["intensity"] for e in entries if e.get("intensity")]
        context["avg_intensity"] = (
            round(sum(intensities) / len(intensities), 2) if intensities else 0.0
        )
        counts: dict[str, int] = {}
        for entry in entries:
            emotion = entry.get("emotion")
            if emotion:
                counts[emotion] = counts.get(emotion, 0) + 1
        context["dominant_emotion"] = max(counts, key=lambda name: counts[name]) if counts else ""
        context["top_tags"] = sorted(
            {tag for entry in entries for tag in (entry.get("tags") or [])}
        )
    return context


async def _load_profile(db: Any, user_id: str) -> dict[str, Any]:
    from sqlalchemy import text

    row = (
        (await db.execute(text("SELECT * FROM user_profiles WHERE user_id = :uid"), {"uid": user_id}))
        .mappings()
        .first()
    )
    if not row:
        return {}
    return {
        "strengths": row.get("strengths") or [],
        "blind_spots": row.get("blind_spots") or [],
        "preferences": row.get("preferences") or [],
        "long_term_theme": row.get("long_term_theme") or "",
    }


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result

