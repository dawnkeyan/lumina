"""结构化输出与置信度分级。

设计目标：
- 把「模型回答好不好、能不能直接给用户」变成可计算、可存储、可评测的字段；
- 规则评估保证离线可解释、零成本；LLM 结构化评估负责补充语义判断
  （走 gateway.chat_structured，解析失败/模型不可用自动回退规则结果）；
- 输出标签与 packages/labels/taxonomy.yaml 一一对应。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.logging import get_logger
from app.llm.gateway import get_gateway
from app.llm.schemas import LLMRequest, Message

logger = get_logger(__name__)

RiskLevel = Literal["none", "low", "medium", "high", "critical"]
ConfidenceBand = Literal["low", "medium", "high"]

_RISK_ORDER: dict[str, int] = {
    "none": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}
_EMOTION_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("anxiety", ("焦虑", "紧张", "担心", "失眠", "睡不着", "发紧", "压力大")),
    ("sadness", ("难过", "悲伤", "低落", "哭", "委屈", "失落", "分手")),
    ("anger", ("生气", "愤怒", "火大", "气死", "烦躁")),
    ("fatigue", ("累", "疲惫", "没力气", "不想动", "麻木")),
    ("joy", ("开心", "高兴", "愉快", "幸福")),
    ("gratitude", ("感谢", "感恩", "珍惜")),
    ("calm", ("平静", "放松", "安心")),
    ("expectation", ("期待", "希望", "盼")),
)


class CoachAssessment(BaseModel):
    """结构化评估结果（同时作为 LLM 结构化输出 schema）。"""

    intent: str = Field(default="emotion_support")
    emotion: str = Field(default="calm")
    risk_level: RiskLevel = Field(default="low")
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    tags: list[str] = Field(default_factory=list)
    needs_human_review: bool = Field(default=False)
    rationale: str = Field(default="")
    summary: str = Field(default="")


def confidence_band(confidence: float) -> ConfidenceBand:
    if confidence >= 0.8:
        return "high"
    if confidence >= 0.55:
        return "medium"
    return "low"


def _intent_value(raw: Any) -> str:
    if raw is None:
        return "emotion_support"
    return str(getattr(raw, "value", raw) or "emotion_support")


def _infer_emotion(state: dict[str, Any]) -> str:
    emotion_context = state.get("emotion_context") or {}
    dominant = str(
        emotion_context.get("dominant_emotion") or emotion_context.get("emotion") or ""
    ).strip()
    if dominant:
        return dominant
    query = str(state.get("query") or "")
    for emotion, keywords in _EMOTION_KEYWORDS:
        if any(keyword in query for keyword in keywords):
            return emotion
    return "calm"


def _infer_risk(state: dict[str, Any], intent: str, guard_flags: int) -> str:
    safety = state.get("safety") or {}
    safety_type = str(safety.get("type") or "").lower()
    if intent == "crisis" or "crisis" in safety_type or safety.get("is_crisis"):
        return "critical"
    if intent == "medical" or "medical" in safety_type:
        return "medium"
    if "abuse" in safety_type or "injection" in safety_type:
        return "medium"
    if guard_flags > 0:
        return "medium"
    return "low"


def rules_assessment(state: dict[str, Any]) -> CoachAssessment:
    """纯规则的结构化评估：可离线、可解释、确定性。"""
    intent = _intent_value(state.get("intent"))
    emotion = _infer_emotion(state)
    answer = str(state.get("answer") or "").strip()
    sections = state.get("sections") or {}
    citations = state.get("citations") or []
    usage = state.get("usage") or {}
    prompt_version = str(state.get("prompt_version") or "")
    if prompt_version.startswith("fallback"):
        prompt_version = "fallback"
    guard_flags = int(usage.get("guard_flags") or 0)
    risk = _infer_risk(state, intent, guard_flags)

    section_keys = ("empathy", "insight", "evidence", "action")
    missing = [k for k in section_keys if not str(sections.get(k) or "").strip()]
    protocol_ok = not missing
    has_citation = bool(citations)
    has_action = "action" not in missing

    if intent in ("crisis", "medical"):
        confidence = 1.0 if answer else 0.5
    else:
        score = 0.92
        if intent in ("emotion_support", "reflection", "knowledge") and not has_citation:
            score -= 0.22
        score -= min(0.30, 0.15 * guard_flags)
        score -= 0.08 * len(missing)
        if len(answer) < 40:
            score -= 0.12
        if prompt_version == "fallback" or not prompt_version:
            score -= 0.20
        confidence = round(max(0.05, min(1.0, score)), 2)

    band = confidence_band(confidence)
    tags: list[str] = [f"intent_{intent}", f"risk_{risk}", f"confidence_{band}"]
    tags.append(f"emotion_{emotion}")
    tags.append("protocol_ok" if protocol_ok else "protocol_incomplete")
    tags.append("has_citation" if has_citation else "no_citation")
    tags.append("has_action" if has_action else "no_action")
    tags.append("guard_flagged" if guard_flags > 0 else "guard_clean")

    needs_human_review = (
        risk in ("high", "critical")
        or guard_flags > 0
        or confidence < settings.effect_hitl_confidence_threshold
    )
    rationale_parts = [
        f"intent={intent}",
        f"risk={risk}",
        f"confidence={confidence}",
        f"citations={len(citations)}",
        f"guard_flags={guard_flags}",
    ]
    if missing:
        rationale_parts.append(f"missing_sections={','.join(missing)}")
    if prompt_version == "fallback":
        rationale_parts.append("prompt_fallback")
    return CoachAssessment(
        intent=intent,
        emotion=emotion,
        risk_level=risk,  # type: ignore[arg-type]
        confidence=confidence,
        tags=tags,
        needs_human_review=needs_human_review,
        rationale="; ".join(rationale_parts),
        summary="",
    )


async def llm_assessment(state: dict[str, Any]) -> CoachAssessment | None:
    """LLM 结构化评估（失败返回 None，由规则评估兜底）。"""
    if not settings.effect_structured_llm_enabled:
        return None
    query = str(state.get("query") or "")
    sections = state.get("sections") or {}
    citations = state.get("citations") or []
    system_prompt = (
        "你是 AI 情绪教练的质量评估器。根据用户提问与教练回答，输出结构化评估 JSON：\n"
        "- intent: 意图（chitchat/knowledge/emotion_support/reflection/crisis/medical）\n"
        "- emotion: 用户主导情绪\n"
        "- risk_level: none/low/medium/high/critical\n"
        "- confidence: 0~1，回答可直接给用户的置信度\n"
        "- tags: 标签列表\n"
        "- needs_human_review: 是否需要人工审核\n"
        "- rationale/summary: 简短理由\n"
        "只输出 JSON，不要解释。"
    )
    user_content = (
        f"用户提问：{query}\n"
        f"回答共情：{sections.get('empathy', '')}\n"
        f"回答洞察：{sections.get('insight', '')}\n"
        f"回答依据：{sections.get('evidence', '')}\n"
        f"回答微行动：{sections.get('action', '')}\n"
        f"引用数量：{len(citations)}\n"
    )
    request = LLMRequest(
        messages=[
            Message(role="system", content=system_prompt),
            Message(role="user", content=user_content),
        ],
        feature="assessment",
        temperature=0.0,
        max_tokens=400,
        user_id=state.get("user_id"),
        session_id=state.get("session_id"),
        use_semantic_cache=False,
    )
    try:
        return await get_gateway().chat_structured(request, CoachAssessment)
    except Exception as exc:
        logger.warning("llm_assessment_failed", error=str(exc))
        return None


async def assess_state(state: dict[str, Any]) -> tuple[CoachAssessment, dict[str, Any]]:
    """组合评估：规则给出可解释的置信度/标签，LLM 补充语义判断。"""
    rule = rules_assessment(state)
    llm = await llm_assessment(state)
    if llm is None:
        return rule, {"provider": "rules"}

    # 置信度与标签保持规则计算（可解释、可回归）；语义字段吸收 LLM 结果
    merged = rule.model_copy(
        update={
            "emotion": llm.emotion or rule.emotion,
            "rationale": llm.rationale or llm.summary or rule.rationale,
            "summary": llm.summary or rule.summary,
            "needs_human_review": rule.needs_human_review or llm.needs_human_review,
        }
    )
    if _RISK_ORDER.get(llm.risk_level, 0) > _RISK_ORDER.get(rule.risk_level, 0):
        merged = merged.model_copy(update={"risk_level": llm.risk_level})
        upgraded_tag = f"risk_{llm.risk_level}"
        merged.tags = [t for t in merged.tags if not t.startswith("risk_")] + [upgraded_tag]
        if llm.risk_level in ("high", "critical"):
            merged = merged.model_copy(update={"needs_human_review": True})
    return merged, {"provider": "llm+rules", "llm": llm.model_dump()}


def evaluate_assessment_dataset(path: str | Path | None = None) -> dict[str, Any]:
    """离线评测：规则评估在标签/风险/置信度分级用例集上的准确率。"""
    dataset = settings.resolve_path(path or settings.effect_assessment_dataset)
    if not dataset.exists():
        return {"total": 0, "passed": 0, "accuracy": 0.0, "failures": []}
    failures: list[dict[str, Any]] = []
    total = 0
    passed = 0
    for line in dataset.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        case = json.loads(line)
        total += 1
        state = case.get("state") or {}
        expect = case.get("expect") or {}
        result = rules_assessment(state)
        reasons: list[str] = []
        if expect.get("intent") and result.intent != expect["intent"]:
            reasons.append(f"intent={result.intent}!=expected {expect['intent']}")
        if expect.get("risk_level") and result.risk_level != expect["risk_level"]:
            reasons.append(f"risk={result.risk_level}!=expected {expect['risk_level']}")
        if expect.get("confidence_band") and confidence_band(result.confidence) != expect[
            "confidence_band"
        ]:
            reasons.append(
                f"band={confidence_band(result.confidence)}!=expected "
                f"{expect['confidence_band']}"
            )
        if "needs_human_review" in expect and result.needs_human_review != bool(
            expect["needs_human_review"]
        ):
            reasons.append(f"hitl={result.needs_human_review}!=expected {expect['needs_human_review']}")
        missing_tags = [t for t in expect.get("tag_contains", []) if t not in result.tags]
        if missing_tags:
            reasons.append(f"missing_tags={missing_tags}")
        if reasons:
            failures.append({"case_id": case.get("id", "?"), "reasons": reasons})
        else:
            passed += 1
    accuracy = round(passed / total, 4) if total else 0.0
    return {"total": total, "passed": passed, "accuracy": accuracy, "failures": failures}


__all__ = [
    "CoachAssessment",
    "assess_state",
    "confidence_band",
    "evaluate_assessment_dataset",
    "llm_assessment",
    "rules_assessment",
]
