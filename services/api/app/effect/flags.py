"""特征灰度（feature flag）：确定性分桶 + 变体分配 + Turn 级追溯。"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.effect.models import FeatureFlag, FlagAssignment
from app.harness.ids import new_id

# 业务默认灰度：首次访问时惰性写入 DB，之后可通过 API 调整
DEFAULT_FLAGS: dict[str, dict[str, Any]] = {
    "similar_cases": {
        "description": "相似案例参考检索（案例级 RAG）",
        "enabled": True,
        "rollout_percent": 100,
        "variants": {"on": 100},
    },
    "hitl_gate": {
        "description": "低置信度/守卫告警回答进入人工审核",
        "enabled": True,
        "rollout_percent": 100,
        "variants": {"on": 100},
    },
    "coach_gray_style": {
        "description": "回答风格灰度实验（control / treatment）",
        "enabled": True,
        "rollout_percent": 30,
        "variants": {"control": 70, "treatment": 30},
    },
}


def _bucket(seed: str) -> int:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]
    return int(digest, 16) % 100


def pick_variant(
    flag_key: str,
    user_id: str,
    *,
    enabled: bool,
    rollout_percent: int,
    variants: dict[str, Any] | None,
) -> str:
    """确定性分桶：同一 (flag, user) 永远命中同一变体。

    - 未开启 / rollout<=0 -> "off"
    - 用户桶号 >= rollout_percent -> "off"
    - 命中灰度后按 variants 权重二次分桶选择变体；权重为空时回退 "on"
    """
    if not enabled or rollout_percent <= 0:
        return "off"
    if _bucket(f"{flag_key}:{user_id}") >= rollout_percent:
        return "off"
    items = [(str(k), int(v)) for k, v in (variants or {}).items() if int(v) > 0]
    if not items:
        return "on"
    total = sum(weight for _, weight in items)
    roll = _bucket(f"{flag_key}:variant:{user_id}") * total / 100.0
    cumulative = 0.0
    for name, weight in items:
        cumulative += weight
        if roll < cumulative:
            return name
    return items[-1][0]


def flag_to_dict(flag: FeatureFlag) -> dict[str, Any]:
    return {
        "key": flag.key,
        "description": flag.description,
        "enabled": bool(flag.enabled),
        "rollout_percent": int(flag.rollout_percent),
        "variants": dict(flag.variants or {}),
        "updated_at": flag.updated_at,
    }


async def ensure_default_flags(db: AsyncSession) -> None:
    for key, spec in DEFAULT_FLAGS.items():
        existing = await db.get(FeatureFlag, key)
        if existing is not None:
            continue
        db.add(
            FeatureFlag(
                key=key,
                description=spec["description"],
                enabled=bool(spec["enabled"]),
                rollout_percent=int(spec["rollout_percent"]),
                variants=dict(spec["variants"]),
            )
        )
    await db.flush()


async def list_flags(db: AsyncSession) -> list[FeatureFlag]:
    await ensure_default_flags(db)
    rows = (await db.execute(select(FeatureFlag).order_by(FeatureFlag.key))).scalars().all()
    return list(rows)


async def get_flag(db: AsyncSession, key: str) -> FeatureFlag | None:
    await ensure_default_flags(db)
    return await db.get(FeatureFlag, key)


async def upsert_flag(
    db: AsyncSession,
    key: str,
    *,
    description: str | None = None,
    enabled: bool | None = None,
    rollout_percent: int | None = None,
    variants: dict[str, Any] | None = None,
) -> FeatureFlag:
    await ensure_default_flags(db)
    flag = await db.get(FeatureFlag, key)
    if flag is None:
        if key not in DEFAULT_FLAGS:
            raise NotFoundError(f"未知的灰度开关：{key}")
        flag = FeatureFlag(key=key, description="", enabled=True, rollout_percent=100, variants={})
        db.add(flag)
    if description is not None:
        flag.description = description
    if enabled is not None:
        flag.enabled = enabled
    if rollout_percent is not None:
        flag.rollout_percent = rollout_percent
    if variants is not None:
        flag.variants = variants
    await db.flush()
    return flag


async def preview_assignments(
    db: AsyncSession, user_id: str, flag_key: str | None = None
) -> dict[str, str]:
    flags = await list_flags(db)
    result: dict[str, str] = {}
    for flag in flags:
        if flag_key and flag.key != flag_key:
            continue
        result[flag.key] = pick_variant(
            flag.key,
            user_id,
            enabled=bool(flag.enabled),
            rollout_percent=int(flag.rollout_percent),
            variants=dict(flag.variants or {}),
        )
    return result


async def load_assignments_for_turn(
    db: AsyncSession, user_id: str, turn_id: str
) -> dict[str, str]:
    """计算并记录当前 Turn 命中的全部灰度变体（幂等：同 turn 不重复写入）。"""
    flags = await list_flags(db)
    existing_rows = (
        (
            await db.execute(
                select(FlagAssignment).where(
                    FlagAssignment.turn_id == turn_id, FlagAssignment.user_id == user_id
                )
            )
        )
        .scalars()
        .all()
    )
    existing = {row.flag_key: row.variant for row in existing_rows}
    assignments: dict[str, str] = {}
    for flag in flags:
        variant = pick_variant(
            flag.key,
            user_id,
            enabled=bool(flag.enabled),
            rollout_percent=int(flag.rollout_percent),
            variants=dict(flag.variants or {}),
        )
        assignments[flag.key] = variant
        if flag.key not in existing:
            db.add(
                FlagAssignment(
                    id=new_id("fa"),
                    flag_key=flag.key,
                    user_id=user_id,
                    variant=variant,
                    turn_id=turn_id,
                )
            )
    await db.flush()
    return assignments


__all__ = [
    "DEFAULT_FLAGS",
    "ensure_default_flags",
    "flag_to_dict",
    "get_flag",
    "list_flags",
    "load_assignments_for_turn",
    "pick_variant",
    "preview_assignments",
    "upsert_flag",
]
