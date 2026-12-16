"""效果工程 API 的 Pydantic 契约。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CaseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    scenario: str = Field(default="general", max_length=64)
    tags: list[str] = Field(default_factory=list, max_length=12)
    input_text: str = Field(min_length=1, max_length=2000)
    answer_text: str = Field(min_length=1, max_length=4000)
    outcome: Literal["helpful", "neutral", "ineffective"] = "helpful"
    quality_score: float = Field(default=0.8, ge=0.0, le=1.0)
    source: str = Field(default="manual", max_length=32)


class CaseSeedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str | None = Field(default=None, max_length=300)


class CaseSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=3, ge=1, le=10)
    min_similarity: float = Field(default=0.05, ge=-1.0, le=1.0)
    scenario: str | None = Field(default=None, max_length=64)


class FlagUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, max_length=1000)
    enabled: bool | None = None
    rollout_percent: int | None = Field(default=None, ge=0, le=100)
    variants: dict[str, int] | None = None


class FlagPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str | None = Field(default=None, max_length=64)
    flag_key: str | None = Field(default=None, max_length=64)


class HitlResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=2000)
    mode: Literal["sync", "async"] = "sync"
    timeout_seconds: int | None = Field(default=None, ge=1, le=600)


class SftExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str | None = Field(default=None, max_length=300)
    min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    limit: int = Field(default=1000, ge=1, le=10000)
    include_all: bool = False


class AssessmentEvalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str | None = Field(default=None, max_length=300)


class EffectListOut(BaseModel):
    items: list[dict[str, Any]]
    total: int = 0
