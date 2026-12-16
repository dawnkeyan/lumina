"""LLM 效果工程化 API。

提供标签体系、相似案例库、HITL 审核队列、灰度开关、效果分析、SFT 导出与审计追溯。
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import get_user_id
from app.core.config import settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.db.session import session_scope
from app.effect import analysis as effect_analysis
from app.effect import cases as case_service
from app.effect import flags as flag_service
from app.effect import hitl as hitl_service
from app.effect.models import HitlReview
from app.effect.structured import evaluate_assessment_dataset
from app.effect.taxonomy import load_taxonomy
from app.harness import repository as repo
from app.harness.events import append_event_standalone
from app.harness.runtime import get_dispatcher, get_runner
from app.harness.state_machine import TurnEventType, TurnStatus
from app.schemas.effect import (
    AssessmentEvalRequest,
    CaseCreate,
    CaseSearchRequest,
    CaseSeedRequest,
    EffectListOut,
    FlagPreviewRequest,
    FlagUpdate,
    HitlResolveRequest,
    SftExportRequest,
)
from app.schemas.harness import turn_to_out

router = APIRouter()

_background_tasks: set[asyncio.Task[Any]] = set()


def _spawn_background(coro: Any) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


# --------------------------------------------------------------------------- #
# 标签体系
# --------------------------------------------------------------------------- #
@router.get("/taxonomy")
async def get_taxonomy() -> dict[str, Any]:
    return load_taxonomy()


# --------------------------------------------------------------------------- #
# 相似案例库
# --------------------------------------------------------------------------- #
@router.get("/cases", response_model=EffectListOut)
async def list_cases(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    scenario: str | None = Query(default=None),
) -> EffectListOut:
    async with session_scope() as db:
        rows = await case_service.list_cases(
            db, limit=limit, offset=offset, scenario=scenario
        )
    return EffectListOut(items=rows, total=len(rows))


@router.post("/cases", status_code=201)
async def create_case(payload: CaseCreate) -> dict[str, Any]:
    async with session_scope() as db:
        return await case_service.create_case(
            db,
            case_id=payload.id,
            title=payload.title,
            scenario=payload.scenario,
            tags=payload.tags,
            input_text=payload.input_text,
            answer_text=payload.answer_text,
            outcome=payload.outcome,
            quality_score=payload.quality_score,
            source=payload.source,
        )


@router.post("/cases/seed")
async def seed_cases(payload: CaseSeedRequest | None = None) -> dict[str, Any]:
    body = payload or CaseSeedRequest()
    async with session_scope() as db:
        return await case_service.seed_similar_cases(db, body.path)


@router.post("/cases/search", response_model=EffectListOut)
async def search_cases(payload: CaseSearchRequest) -> EffectListOut:
    async with session_scope() as db:
        rows = await case_service.search_similar_cases(
            db,
            payload.query,
            top_k=payload.top_k,
            min_similarity=payload.min_similarity,
            scenario=payload.scenario,
        )
    return EffectListOut(items=rows, total=len(rows))


# --------------------------------------------------------------------------- #
# Human-in-the-loop
# --------------------------------------------------------------------------- #
@router.get("/hitl/reviews", response_model=EffectListOut)
async def list_hitl_reviews(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> EffectListOut:
    async with session_scope() as db:
        rows = await hitl_service.list_reviews(
            db, status=status, limit=limit, offset=offset
        )
        items = [hitl_service.review_to_dict(row) for row in rows]
    return EffectListOut(items=items, total=len(items))


@router.get("/hitl/stats")
async def hitl_stats() -> dict[str, Any]:
    async with session_scope() as db:
        return await hitl_service.hitl_stats(db)


@router.post("/hitl/reviews/{review_id}/resolve")
async def resolve_hitl_review(
    review_id: str,
    payload: HitlResolveRequest,
    response: Response,
    user_id: str = Depends(get_user_id),
) -> Any:
    async with session_scope() as db:
        review = await db.get(HitlReview, review_id)
        if review is None:
            raise NotFoundError("审核记录不存在")
        turn = await repo.get_turn(db, review.turn_id)
        if turn is None:
            raise NotFoundError("关联的 Turn 不存在")
        if turn.user_id != user_id:
            raise ForbiddenError("无权处理该审核记录")

    if TurnStatus(turn.status) != TurnStatus.WAITING_HUMAN:
        raise ConflictError(f"Turn 当前状态为 {turn.status}，不处于等待人工审核状态")

    decision_payload = {
        "decision": payload.decision,
        "note": payload.note,
        "reviewer_id": user_id,
        "review_id": review_id,
    }
    await append_event_standalone(turn.id, TurnEventType.HUMAN_DECISION, decision_payload)

    runner = get_runner()
    resumed = await runner.resume_turn(
        turn.id,
        user_id=user_id,
        mode=payload.mode,
        timeout_seconds=payload.timeout_seconds,
        input_patch={"human_decision": decision_payload},
    )
    if payload.mode == "async":
        if not await get_dispatcher().enqueue(
            turn.id, resume=True, timeout_seconds=payload.timeout_seconds
        ):
            _spawn_background(
                runner.execute(
                    turn.id, resume=True, timeout_seconds=payload.timeout_seconds
                )
            )
        response.status_code = 202
        return turn_to_out(await runner.get_turn(resumed.id))

    await runner.execute(
        resumed.id, resume=True, timeout_seconds=payload.timeout_seconds
    )
    return turn_to_out(await runner.get_turn(resumed.id))


# --------------------------------------------------------------------------- #
# 灰度开关
# --------------------------------------------------------------------------- #
@router.get("/flags")
async def list_flags() -> dict[str, Any]:
    async with session_scope() as db:
        rows = await flag_service.list_flags(db)
        items = [flag_service.flag_to_dict(row) for row in rows]
    return {"items": items, "total": len(items)}


@router.put("/flags/{key}")
async def update_flag(key: str, payload: FlagUpdate) -> dict[str, Any]:
    if payload.variants is not None and any(v < 0 for v in payload.variants.values()):
        raise ValidationError("variants 权重必须为非负整数")
    async with session_scope() as db:
        flag = await flag_service.upsert_flag(
            db,
            key,
            description=payload.description,
            enabled=payload.enabled,
            rollout_percent=payload.rollout_percent,
            variants=payload.variants,
        )
        return flag_service.flag_to_dict(flag)


@router.post("/flags/preview")
async def preview_flags(
    payload: FlagPreviewRequest,
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    target_user = payload.user_id or user_id
    async with session_scope() as db:
        assignments = await flag_service.preview_assignments(
            db, target_user, flag_key=payload.flag_key
        )
    return {"user_id": target_user, "assignments": assignments}


# --------------------------------------------------------------------------- #
# 效果分析 / 离线评测 / SFT / 审计
# --------------------------------------------------------------------------- #
@router.get("/eval/analysis")
async def eval_analysis(
    limit: int = Query(default=1000, ge=1, le=5000),
) -> dict[str, Any]:
    async with session_scope() as db:
        return await effect_analysis.analyze_effects(db, limit=limit)


@router.post("/eval/assessment")
async def eval_assessment(payload: AssessmentEvalRequest | None = None) -> dict[str, Any]:
    body = payload or AssessmentEvalRequest()
    return evaluate_assessment_dataset(body.path)


@router.post("/sft/export")
async def sft_export(payload: SftExportRequest | None = None) -> dict[str, Any]:
    body = payload or SftExportRequest()
    async with session_scope() as db:
        return await effect_analysis.export_sft(
            db,
            path=body.path,
            min_confidence=body.min_confidence,
            limit=body.limit,
            include_all=body.include_all,
        )


@router.get("/audit/{turn_id}")
async def audit_turn(
    turn_id: str,
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    async with session_scope() as db:
        turn = await repo.get_turn(db, turn_id)
        if turn is None:
            raise NotFoundError("Turn 不存在")
        if turn.user_id != user_id:
            raise ForbiddenError("无权访问该 Turn")
        return await effect_analysis.audit_turn(db, turn_id)


@router.get("/config")
async def effect_config() -> dict[str, Any]:
    """当前效果工程关键参数（便于前端/排障确认线上配置）。"""
    return {
        "similar_cases_top_k": settings.effect_similar_cases_top_k,
        "similar_cases_min_similarity": settings.effect_similar_cases_min_similarity,
        "structured_llm_enabled": settings.effect_structured_llm_enabled,
        "hitl_confidence_threshold": settings.effect_hitl_confidence_threshold,
        "sft_min_confidence": settings.effect_sft_min_confidence,
        "sft_export_path": settings.effect_sft_export_path,
    }
