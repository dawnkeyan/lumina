"""相似案例库：pgvector 语义检索 + 种子导入。

与知识库 RAG 的区别：
- 知识库是「理论依据」（带引用编号，进入 <依据>）
- 相似案例是「同情境下的干预范例」（只做风格/行动参考，不生成引用编号）
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import session_scope
from app.effect.models import SimilarCase
from app.harness.ids import new_id
from app.llm.gateway import get_gateway

logger = get_logger(__name__)

_CASE_COLUMNS = (
    "id, title, scenario, tags, input_text, answer_text, outcome, quality_score, source"
)


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vector) + "]"


def _row_to_case(row: Any, *, similarity: float | None = None) -> dict[str, Any]:
    item = {
        "id": str(row["id"]),
        "title": str(row["title"]),
        "scenario": str(row["scenario"]),
        "tags": list(row["tags"] or []),
        "input_text": str(row["input_text"]),
        "answer_text": str(row["answer_text"]),
        "outcome": str(row["outcome"]),
        "quality_score": float(row["quality_score"] or 0.0),
        "source": str(row["source"]),
    }
    if similarity is not None:
        item["similarity"] = round(similarity, 4)
    return item


def load_case_seed_rows(path: str | Path | None = None) -> list[dict[str, Any]]:
    dataset = settings.resolve_path(path or settings.effect_similar_cases_dataset)
    if not dataset.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in dataset.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            logger.warning("similar_case_bad_line", path=str(dataset))
    return rows


async def _embed_case_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    vectors: list[list[float]] = []
    gateway = get_gateway()
    batch_size = max(1, settings.embedding_batch_size)
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        result = await gateway.embed(batch)
        vectors.extend(result.vectors)
    return vectors


async def seed_similar_cases(
    db: AsyncSession, path: str | Path | None = None
) -> dict[str, int]:
    rows = load_case_seed_rows(path)
    if not rows:
        return {"total": 0, "seeded": 0}
    texts = [
        f"{row.get('title', '')} {row.get('scenario', '')} {row.get('input_text', '')}".strip()
        for row in rows
    ]
    vectors = await _embed_case_texts(texts)
    sql = text(
        """
        INSERT INTO similar_cases
            (id, title, scenario, tags, input_text, answer_text, outcome,
             quality_score, source, embedding, created_at, updated_at)
        VALUES
            (:id, :title, :scenario, CAST(:tags AS text[]), :input_text, :answer_text,
             :outcome, :quality_score, :source, CAST(:embedding AS vector), now(), now())
        ON CONFLICT (id) DO UPDATE SET
            title = EXCLUDED.title,
            scenario = EXCLUDED.scenario,
            tags = EXCLUDED.tags,
            input_text = EXCLUDED.input_text,
            answer_text = EXCLUDED.answer_text,
            outcome = EXCLUDED.outcome,
            quality_score = EXCLUDED.quality_score,
            source = EXCLUDED.source,
            embedding = EXCLUDED.embedding,
            updated_at = now()
        """
    )
    seeded = 0
    for row, vector in zip(rows, vectors, strict=False):
        case_id = str(row.get("id") or new_id("sc"))
        await db.execute(
            sql,
            {
                "id": case_id,
                "title": str(row.get("title") or case_id),
                "scenario": str(row.get("scenario") or "general"),
                "tags": list(row.get("tags") or []),
                "input_text": str(row.get("input_text") or ""),
                "answer_text": str(row.get("answer_text") or ""),
                "outcome": str(row.get("outcome") or "helpful"),
                "quality_score": float(row.get("quality_score") or 0.8),
                "source": str(row.get("source") or "curated"),
                "embedding": _vector_literal(vector),
            },
        )
        seeded += 1
    return {"total": len(rows), "seeded": seeded}


async def create_case(
    db: AsyncSession,
    *,
    title: str,
    scenario: str,
    tags: list[str],
    input_text: str,
    answer_text: str,
    outcome: str = "helpful",
    quality_score: float = 0.8,
    source: str = "manual",
    case_id: str | None = None,
) -> dict[str, Any]:
    cid = case_id or new_id("sc")
    text_for_embed = f"{title} {scenario} {input_text}".strip()
    vectors = await _embed_case_texts([text_for_embed])
    vector = vectors[0] if vectors else []
    await db.execute(
        text(
            """
            INSERT INTO similar_cases
                (id, title, scenario, tags, input_text, answer_text, outcome,
                 quality_score, source, embedding, created_at, updated_at)
            VALUES
                (:id, :title, :scenario, CAST(:tags AS text[]), :input_text, :answer_text,
                 :outcome, :quality_score, :source, CAST(:embedding AS vector), now(), now())
            """
        ),
        {
            "id": cid,
            "title": title,
            "scenario": scenario,
            "tags": tags,
            "input_text": input_text,
            "answer_text": answer_text,
            "outcome": outcome,
            "quality_score": quality_score,
            "source": source,
            "embedding": _vector_literal(vector),
        },
    )
    case = await get_case(db, cid)
    return case or {"id": cid}


async def get_case(db: AsyncSession, case_id: str) -> dict[str, Any] | None:
    row = (
        (
            await db.execute(
                text(f"SELECT {_CASE_COLUMNS} FROM similar_cases WHERE id = :id"),
                {"id": case_id},
            )
        )
        .mappings()
        .first()
    )
    return _row_to_case(row) if row else None


async def list_cases(
    db: AsyncSession,
    *,
    limit: int = 50,
    offset: int = 0,
    scenario: str | None = None,
) -> list[dict[str, Any]]:
    rows = (
        (
            await db.execute(
                text(
                    f"""
                    SELECT {_CASE_COLUMNS}
                    FROM similar_cases
                    WHERE (CAST(:scenario AS text) IS NULL OR scenario = CAST(:scenario AS text))
                    ORDER BY quality_score DESC, created_at DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                {"scenario": scenario, "limit": limit, "offset": offset},
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_case(row) for row in rows]


async def search_similar_cases(
    db: AsyncSession,
    query: str,
    *,
    top_k: int = 3,
    min_similarity: float = 0.05,
    scenario: str | None = None,
) -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []
    try:
        vectors = await _embed_case_texts([query])
    except Exception as exc:
        logger.warning("similar_cases_embed_failed", error=str(exc))
        return []
    if not vectors:
        return []
    rows = (
        (
            await db.execute(
                text(
                    f"""
                    SELECT {_CASE_COLUMNS},
                           1 - (embedding <=> CAST(:vec AS vector)) AS similarity
                    FROM similar_cases
                    WHERE embedding IS NOT NULL
                      AND (CAST(:scenario AS text) IS NULL OR scenario = CAST(:scenario AS text))
                    ORDER BY embedding <=> CAST(:vec AS vector)
                    LIMIT :limit
                    """
                ),
                {
                    "vec": _vector_literal(vectors[0]),
                    "scenario": scenario,
                    "limit": max(top_k * 3, top_k),
                },
            )
        )
        .mappings()
        .all()
    )
    results: list[dict[str, Any]] = []
    for row in rows:
        similarity = float(row["similarity"] or 0.0)
        if similarity < min_similarity:
            continue
        results.append(_row_to_case(row, similarity=similarity))
        if len(results) >= top_k:
            break
    return results


async def find_similar_cases_for_state(state: dict[str, Any]) -> list[dict[str, Any]]:
    """供工作流调用：按灰度开关与用户上下文检索相似案例（失败降级为空）。"""
    assignments = state.get("flag_assignments") or {}
    if str(assignments.get("similar_cases") or "on") == "off":
        return []
    query = str(state.get("query") or "").strip()
    emotion_context = state.get("emotion_context") or {}
    dominant = str(emotion_context.get("dominant_emotion") or "").strip()
    search_text = f"{query} {dominant}".strip()
    if not search_text:
        return []
    try:
        async with session_scope() as db:
            return await search_similar_cases(
                db,
                search_text,
                top_k=settings.effect_similar_cases_top_k,
                min_similarity=settings.effect_similar_cases_min_similarity,
            )
    except Exception as exc:
        logger.warning("similar_cases_lookup_failed", error=str(exc))
        return []


def case_orm_to_dict(case: SimilarCase) -> dict[str, Any]:
    return {
        "id": case.id,
        "title": case.title,
        "scenario": case.scenario,
        "tags": list(case.tags or []),
        "input_text": case.input_text,
        "answer_text": case.answer_text,
        "outcome": case.outcome,
        "quality_score": float(case.quality_score),
        "source": case.source,
    }


__all__ = [
    "case_orm_to_dict",
    "create_case",
    "find_similar_cases_for_state",
    "get_case",
    "list_cases",
    "load_case_seed_rows",
    "search_similar_cases",
    "seed_similar_cases",
]
