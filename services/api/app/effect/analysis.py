"""效果数据分析：评测切片、审计追溯、SFT 数据导出。"""

from __future__ import annotations

import contextlib
import json
from collections import Counter
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import NotFoundError
from app.effect.hitl import review_to_dict
from app.effect.models import FlagAssignment, HitlReview, SimilarCase
from app.harness.models import AgentMessage, AgentSession, AgentTurn, TurnEvent


async def analyze_effects(db: AsyncSession, *, limit: int = 1000) -> dict[str, Any]:
    """基于成功 Turn 的结构化输出与用户反馈做按维度切片统计。"""
    turns = (
        (
            await db.execute(
                select(AgentTurn)
                .where(AgentTurn.status == "succeeded", AgentTurn.output.is_not(None))
                .order_by(AgentTurn.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    by_intent: Counter[str] = Counter()
    by_balance: Counter[str] = Counter()
    by_risk: Counter[str] = Counter()
    by_tag: Counter[str] = Counter()
    by_variant: dict[str, Counter[str]] = {}
    confidence_sum = 0.0
    confidence_count = 0
    cost_sum = 0.0
    for turn in turns:
        output = turn.output or {}
        if output.get("intent"):
            by_intent[str(output["intent"])] += 1
        assessment = output.get("assessment") or {}
        confidence = output.get("confidence")
        if confidence is None:
            confidence = assessment.get("confidence")
        if isinstance(confidence, (int, float)):
            confidence_sum += float(confidence)
            confidence_count += 1
        band = str(output.get("confidence_band") or assessment.get("confidence_band") or "")
        if band:
            by_balance[band] += 1
        risk = str(assessment.get("risk_level") or "")
        if risk:
            by_risk[risk] += 1
        for tag in output.get("tags") or []:
            by_tag[str(tag)] += 1
        assignments = output.get("flag_assignments") or {}
        for flag_key, variant in assignments.items():
            by_variant.setdefault(str(flag_key), Counter())[str(variant)] += 1
        with contextlib.suppress(TypeError, ValueError):
            cost_sum += float(output.get("cost_cny") or 0.0)

    feedback_rows = (
        (
            await db.execute(
                select(AgentMessage.meta).where(
                    AgentMessage.role == "assistant", AgentMessage.meta.is_not(None)
                )
            )
        )
        .scalars()
        .all()
    )
    ratings: list[float] = []
    reason_counter: Counter[str] = Counter()
    feedback_count = 0
    for meta in feedback_rows:
        feedback = (meta or {}).get("feedback")
        if not isinstance(feedback, dict):
            continue
        feedback_count += 1
        rating = feedback.get("rating")
        if isinstance(rating, (int, float)):
            ratings.append(float(rating))
        reason = feedback.get("reason_code")
        if reason:
            reason_counter[str(reason)] += 1

    hitl_rows = (
        await db.execute(select(HitlReview.status, func.count(HitlReview.id)).group_by(HitlReview.status))
    ).all()
    hitl_by_status = {str(status): int(count) for status, count in hitl_rows}
    case_count = (await db.execute(select(func.count(SimilarCase.id)))).scalar_one()

    return {
        "turns": {
            "total": len(turns),
            "avg_confidence": round(confidence_sum / confidence_count, 4)
            if confidence_count
            else 0.0,
            "total_cost_cny": round(cost_sum, 6),
            "by_intent": dict(by_intent),
            "by_confidence_band": dict(by_balance),
            "by_risk_level": dict(by_risk),
            "by_variant": {key: dict(counter) for key, counter in by_variant.items()},
            "top_tags": by_tag.most_common(20),
        },
        "feedback": {
            "count": feedback_count,
            "avg_rating": round(sum(ratings) / len(ratings), 4) if ratings else 0.0,
            "positive_rate": round(
                sum(1 for r in ratings if r >= 4) / len(ratings), 4
            )
            if ratings
            else 0.0,
            "by_reason": dict(reason_counter),
        },
        "hitl": {"by_status": hitl_by_status, "total": sum(hitl_by_status.values())},
        "similar_cases": {"total": int(case_count or 0)},
    }


async def export_sft(
    db: AsyncSession,
    *,
    path: str | None = None,
    min_confidence: float | None = None,
    limit: int = 1000,
    include_all: bool = False,
) -> dict[str, Any]:
    """把高质量线上 Turn 导出为 SFT JSONL（messages 格式）。

    质量门槛（满足其一即可，除非 include_all）：
    - 置信度 >= effect_sft_min_confidence
    - 人工审核通过（hitl.status == approved）
    - 用户反馈评分 >= 4
    同时剔除以被拒绝（hitl_rejected）、评分 <= 2、内容为空的样本。
    """
    threshold = min_confidence if min_confidence is not None else settings.effect_sft_min_confidence
    target = settings.resolve_path(path or settings.effect_sft_export_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    turns = (
        (
            await db.execute(
                select(AgentTurn)
                .where(AgentTurn.status == "succeeded")
                .order_by(AgentTurn.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    feedback_map: dict[str, dict[str, Any]] = {}
    if turns:
        turn_ids = [t.id for t in turns]
        rows = (
            await db.execute(
                select(AgentMessage.turn_id, AgentMessage.meta).where(
                    AgentMessage.turn_id.in_(turn_ids), AgentMessage.role == "assistant"
                )
            )
        ).all()
        for turn_id, meta in rows:
            feedback = (meta or {}).get("feedback")
            if isinstance(feedback, dict):
                feedback_map[str(turn_id)] = feedback

    exported = 0
    skipped = 0
    with target.open("w", encoding="utf-8") as handle:
        for turn in turns:
            output = turn.output or {}
            content = str(output.get("content") or output.get("answer") or "").strip()
            message = str((turn.input or {}).get("message") or "").strip()
            if not content or not message:
                skipped += 1
                continue
            hitl = output.get("hitl") or {}
            hitl_status = str(hitl.get("status") or "")
            feedback = feedback_map.get(turn.id) or {}
            rating = feedback.get("rating")
            if hitl_status == "rejected" or (isinstance(rating, (int, float)) and rating <= 2):
                skipped += 1
                continue
            assessment = output.get("assessment") or {}
            confidence = output.get("confidence", assessment.get("confidence", 0.0))
            try:
                confidence_value = float(confidence)
            except (TypeError, ValueError):
                confidence_value = 0.0
            qualified = (
                include_all
                or confidence_value >= threshold
                or hitl_status == "approved"
                or (isinstance(rating, (int, float)) and rating >= 4)
            )
            if not qualified:
                skipped += 1
                continue
            row = {
                "id": turn.id,
                "messages": [
                    {"role": "user", "content": message},
                    {"role": "assistant", "content": content},
                ],
                "metadata": {
                    "session_id": turn.session_id,
                    "intent": output.get("intent"),
                    "confidence": confidence_value,
                    "tags": output.get("tags") or [],
                    "prompt_version": output.get("prompt_version"),
                    "flag_assignments": output.get("flag_assignments") or {},
                    "similar_case_ids": [
                        c.get("id") for c in (output.get("similar_cases") or [])
                    ],
                },
            }
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            exported += 1

    return {
        "path": str(target),
        "exported": exported,
        "skipped": skipped,
        "candidates": len(turns),
        "min_confidence": threshold,
    }


async def audit_turn(db: AsyncSession, turn_id: str) -> dict[str, Any]:
    """Turn 级全链路追溯：输入/输出、评估、灰度命中、相似案例、HITL、反馈、事件数。"""
    turn = await db.get(AgentTurn, turn_id)
    if turn is None:
        raise NotFoundError("Turn 不存在")
    output = turn.output or {}
    messages = (
        (
            await db.execute(
                select(AgentMessage)
                .where(AgentMessage.turn_id == turn_id)
                .order_by(AgentMessage.created_at)
            )
        )
        .scalars()
        .all()
    )
    assistant_meta = next(
        (m.meta for m in messages if m.role == "assistant" and m.meta), {}
    )
    reviews = (
        (
            await db.execute(
                select(HitlReview)
                .where(HitlReview.turn_id == turn_id)
                .order_by(HitlReview.created_at)
            )
        )
        .scalars()
        .all()
    )
    assignments = (
        (
            await db.execute(
                select(FlagAssignment).where(FlagAssignment.turn_id == turn_id)
            )
        )
        .scalars()
        .all()
    )
    event_count = (
        await db.execute(
            select(func.count(TurnEvent.id)).where(TurnEvent.turn_id == turn_id)
        )
    ).scalar_one()
    session = await db.get(AgentSession, turn.session_id)
    return {
        "turn": {
            "id": turn.id,
            "session_id": turn.session_id,
            "user_id": turn.user_id,
            "status": turn.status,
            "mode": turn.mode,
            "retry_of": turn.retry_of,
            "created_at": turn.created_at,
            "finished_at": turn.finished_at,
            "input": {"message": (turn.input or {}).get("message")},
        },
        "session": {"id": session.id, "turn_count": session.turn_count}
        if session is not None
        else None,
        "output": {
            "intent": output.get("intent"),
            "content": output.get("content") or output.get("answer"),
            "prompt_version": output.get("prompt_version"),
            "assessment": output.get("assessment") or {},
            "confidence": output.get("confidence"),
            "confidence_band": output.get("confidence_band"),
            "tags": output.get("tags") or [],
            "similar_cases": output.get("similar_cases") or [],
            "flag_assignments": output.get("flag_assignments") or {},
            "hitl": output.get("hitl") or {},
            "usage": output.get("usage") or {},
            "cost_cny": output.get("cost_cny"),
        },
        "feedback": (assistant_meta or {}).get("feedback"),
        "hitl_reviews": [review_to_dict(review) for review in reviews],
        "flag_assignments": [
            {"flag_key": row.flag_key, "variant": row.variant, "created_at": row.created_at}
            for row in assignments
        ],
        "events": int(event_count or 0),
    }


__all__ = ["analyze_effects", "audit_turn", "export_sft"]
