"""Human-in-the-loop（人工审核）队列。"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.effect.models import HitlReview
from app.effect.structured import CoachAssessment, confidence_band
from app.harness.ids import new_id


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def review_to_dict(review: HitlReview) -> dict[str, Any]:
    return {
        "id": review.id,
        "turn_id": review.turn_id,
        "session_id": review.session_id,
        "user_id": review.user_id,
        "message_id": review.message_id,
        "reason": review.reason,
        "status": review.status,
        "confidence": float(review.confidence),
        "confidence_band": review.confidence_band,
        "risk_level": review.risk_level,
        "tags": list(review.tags or []),
        "assessment": dict(review.assessment or {}),
        "reviewer_id": review.reviewer_id,
        "note": review.note,
        "created_at": review.created_at,
        "reviewed_at": review.reviewed_at,
    }


async def create_review(
    db: AsyncSession,
    *,
    turn_id: str,
    session_id: str,
    user_id: str,
    reason: str,
    assessment: CoachAssessment,
    message_id: str | None = None,
) -> HitlReview:
    review = HitlReview(
        id=new_id("hr"),
        turn_id=turn_id,
        session_id=session_id,
        user_id=user_id,
        message_id=message_id,
        reason=reason,
        status="pending",
        confidence=float(assessment.confidence),
        confidence_band=confidence_band(assessment.confidence),
        risk_level=assessment.risk_level,
        tags=list(assessment.tags or []),
        assessment=assessment.model_dump(),
    )
    db.add(review)
    await db.flush()
    return review


async def get_pending_review(db: AsyncSession, turn_id: str) -> HitlReview | None:
    return (
        await db.execute(
            select(HitlReview)
            .where(HitlReview.turn_id == turn_id, HitlReview.status == "pending")
            .order_by(HitlReview.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def resolve_review(
    db: AsyncSession,
    *,
    turn_id: str,
    decision: str,
    reviewer_id: str,
    note: str = "",
    message_id: str | None = None,
) -> HitlReview:
    """更新待审核记录；若不存在则补建一条（保证人工结论可追溯）。"""
    status = "approved" if decision == "approve" else "rejected"
    review = await get_pending_review(db, turn_id)
    now = _now()
    if review is None:
        review = HitlReview(
            id=new_id("hr"),
            turn_id=turn_id,
            session_id="",
            user_id=reviewer_id,
            message_id=message_id,
            reason="human_decision",
            status=status,
            confidence=0.0,
            confidence_band="low",
            risk_level="low",
            tags=[],
            assessment={},
        )
        db.add(review)
    review.status = status
    review.reviewer_id = reviewer_id
    review.note = note
    review.reviewed_at = now
    if message_id:
        review.message_id = message_id
    await db.flush()
    return review


async def list_reviews(
    db: AsyncSession,
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[HitlReview]:
    query = select(HitlReview)
    if status:
        query = query.where(HitlReview.status == status)
    query = query.order_by(HitlReview.created_at.desc()).limit(limit).offset(offset)
    rows = (await db.execute(query)).scalars().all()
    return list(rows)


async def hitl_stats(db: AsyncSession) -> dict[str, Any]:
    rows = (
        await db.execute(
            select(HitlReview.status, HitlReview.confidence_band, func.count(HitlReview.id))
            .group_by(HitlReview.status, HitlReview.confidence_band)
        )
    ).all()
    by_status: dict[str, int] = {}
    by_band: dict[str, int] = {}
    for status, band, count in rows:
        by_status[str(status)] = by_status.get(str(status), 0) + int(count)
        by_band[str(band)] = by_band.get(str(band), 0) + int(count)
    total = sum(by_status.values())
    pending = by_status.get("pending", 0)
    approved = by_status.get("approved", 0)
    rejected = by_status.get("rejected", 0)
    decided = approved + rejected
    return {
        "total": total,
        "pending": pending,
        "approved": approved,
        "rejected": rejected,
        "by_status": by_status,
        "by_confidence_band": by_band,
        "approval_rate": round(approved / decided, 4) if decided else 0.0,
    }


__all__ = [
    "create_review",
    "get_pending_review",
    "hitl_stats",
    "list_reviews",
    "resolve_review",
    "review_to_dict",
]
