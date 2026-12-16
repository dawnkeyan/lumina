"""效果工程相关的持久化模型。

与 Harness 运行态表分离：这里承载「模型能力转化为业务效果」所需的资产：
- similar_cases：相似案例库（pgvector 语义检索，供 RAG 注入参考）
- hitl_reviews：人工审核队列与结论（confidence 低/高风险/强制审核时生成）
- feature_flags / flag_assignments：灰度开关与分桶分配（可追溯每个 Turn 命中的变体）
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import (
    ARRAY,
    Boolean,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base, TZDateTime, VectorType, _now


class SimilarCase(Base):
    """相似案例库条目（案例级 few-shot 参考，带来源与质量分）。"""

    __tablename__ = "similar_cases"
    __table_args__ = (
        Index("idx_similar_cases_scenario", "scenario"),
        Index("idx_similar_cases_tags", "tags", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    scenario: Mapped[str] = mapped_column(String(64), nullable=False, default="general")
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    input_text: Mapped[str] = mapped_column(Text, nullable=False)
    answer_text: Mapped[str] = mapped_column(Text, nullable=False)
    # helpful|neutral|ineffective
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="helpful")
    quality_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.8)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="curated")
    embedding: Mapped[Any] = mapped_column(VectorType(1024), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, onupdate=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return f"<SimilarCase id={self.id!r} scenario={self.scenario!r}>"


class HitlReview(Base):
    """人工审核队列：记录每次挂起的理由、置信度与审核结论。"""

    __tablename__ = "hitl_reviews"
    __table_args__ = (
        Index("idx_hitl_reviews_status", "status", "created_at"),
        Index("idx_hitl_reviews_turn", "turn_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    turn_id: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    message_id: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # pending|approved|rejected|expired
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    confidence_band: Mapped[str] = mapped_column(String(16), nullable=False, default="low")
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, default="low")
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    assessment: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    reviewer_id: Mapped[str | None] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(TZDateTime)

    def __repr__(self) -> str:
        return f"<HitlReview id={self.id!r} turn={self.turn_id!r} status={self.status!r}>"


class FeatureFlag(Base):
    """灰度开关：enabled + rollout_percent + 变体权重。"""

    __tablename__ = "feature_flags"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    rollout_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    variants: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, onupdate=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return f"<FeatureFlag key={self.key!r} enabled={self.enabled!r}>"


class FlagAssignment(Base):
    """灰度分桶落库：某个 Turn 最终命中的变体，支撑效果分析按变体切片。"""

    __tablename__ = "flag_assignments"
    __table_args__ = (
        UniqueConstraint("flag_key", "turn_id", name="uq_flag_assignments_flag_turn"),
        Index("idx_flag_assignments_user", "user_id", "flag_key"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    flag_key: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    variant: Mapped[str] = mapped_column(String(32), nullable=False)
    turn_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        TZDateTime, nullable=False, default=_now, server_default="now()"
    )

    def __repr__(self) -> str:
        return (
            f"<FlagAssignment flag={self.flag_key!r} user={self.user_id!r} "
            f"variant={self.variant!r}>"
        )


__all__ = ["FeatureFlag", "FlagAssignment", "HitlReview", "SimilarCase"]
