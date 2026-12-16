"""Provider 适配层。

职责：把具体的模型服务（云端 OpenAI 兼容 API、本地 vLLM、开发 Mock）统一成
`LLMRequest -> LLMResponse`。上层不感知供应商差异。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.llm.schemas import (
    Embedding,
    FatalProviderError,
    FinishReason,
    LLMRequest,
    LLMResponse,
    RetryableProviderError,
    Usage,
)

logger = get_logger(__name__)


class BaseProvider(ABC):
    """Provider 抽象。"""

    name: str = "base"

    def __init__(self, base_url: str, api_key: str, timeout: int = 60) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    @abstractmethod
    async def chat(self, request: LLMRequest) -> LLMResponse:
        """执行一次非流式对话。"""

    @abstractmethod
    async def embed(self, texts: list[str], model: str) -> Embedding:
        """批量向量化。"""

    async def stream_chat(self, request: LLMRequest) -> AsyncIterator[LLMResponse]:  # noqa: ARG002
        """流式对话的默认实现：不支持流式的 provider 直接报不可重试错误。"""
        if False:  # pragma: no cover - 保持异步生成器语义
            yield LLMResponse(content="", model="", provider=self.name)
        raise FatalProviderError(f"provider {self.name} 不支持流式", code="stream_unsupported")

    async def aclose(self) -> None:  # noqa: B027
        """释放底层连接池（可选钩子）。"""

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.timeout, connect=10.0),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )


class OpenAICompatProvider(BaseProvider):
    """OpenAI 兼容协议适配器。

    覆盖通义千问、DeepSeek、智谱、vLLM、SGLang、Ollama 等绝大多数服务。
    """

    name = "openai-compat"

    async def chat(self, request: LLMRequest) -> LLMResponse:
        model = request.model or settings.llm_model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.to_openai() for m in request.messages],
            "temperature": (
                request.temperature if request.temperature is not None else settings.llm_temperature
            ),
            "max_tokens": request.max_tokens or settings.llm_max_tokens,
            "stream": False,
        }
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.stop:
            payload["stop"] = request.stop
        if request.response_format:
            payload["response_format"] = request.response_format
        if request.seed is not None:
            payload["seed"] = request.seed

        started = time.perf_counter()
        try:
            async with self._client() as client:
                resp = await client.post("/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise RetryableProviderError(f"请求超时: {exc}") from exc
        except httpx.HTTPError as exc:
            raise RetryableProviderError(f"网络错误: {exc}") from exc

        latency_ms = int((time.perf_counter() - started) * 1000)

        if resp.status_code == 429:
            raise RetryableProviderError("触发限流 (429)", code="rate_limited")
        if resp.status_code in (401, 403):
            raise FatalProviderError(f"鉴权失败 ({resp.status_code})", code="auth_failed")
        if resp.status_code >= 500:
            raise RetryableProviderError(f"服务端错误 ({resp.status_code})", code="server_error")
        if resp.status_code >= 400:
            raise FatalProviderError(f"请求被拒绝 ({resp.status_code}): {resp.text[:200]}")

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise RetryableProviderError("响应中无 choices", code="empty_choices")

        choice = choices[0]
        content = (choice.get("message") or {}).get("content") or ""
        usage_raw = data.get("usage") or {}

        return LLMResponse(
            content=content,
            model=data.get("model", model),
            provider=self.name,
            usage=Usage(
                prompt_tokens=int(usage_raw.get("prompt_tokens", 0)),
                completion_tokens=int(usage_raw.get("completion_tokens", 0)),
            ),
            finish_reason=_map_finish_reason(choice.get("finish_reason")),
            latency_ms=latency_ms,
            raw=data,
        )

    async def embed(self, texts: list[str], model: str) -> Embedding:
        if not texts:
            return Embedding(vectors=[], model=model)

        payload = {"model": model, "input": texts, "encoding_format": "float"}
        try:
            async with self._client() as client:
                resp = await client.post("/embeddings", json=payload)
        except httpx.TimeoutException as exc:
            raise RetryableProviderError(f"向量化请求超时: {exc}") from exc
        except httpx.HTTPError as exc:
            raise RetryableProviderError(f"向量化请求失败: {exc}") from exc

        if resp.status_code >= 400:
            raise RetryableProviderError(f"向量化失败 ({resp.status_code})")

        data = resp.json()
        items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
        vectors = [item["embedding"] for item in items]
        usage_raw = data.get("usage") or {}
        return Embedding(
            vectors=vectors,
            model=data.get("model", model),
            usage=Usage(
                prompt_tokens=int(usage_raw.get("prompt_tokens", 0)),
                completion_tokens=int(usage_raw.get("total_tokens", 0)),
            ),
        )

    async def stream_chat(self, request: LLMRequest) -> AsyncIterator[LLMResponse]:
        """流式对话。逐块 yield 增量内容。

        流式下的降级策略比非流式更严格：一旦已经开始向用户输出内容，
        就**不能切换模型**，否则会出现前后半段风格/质量不一致的拼接输出。
        因此流式只在「首个 chunk 之前」允许降级。
        """
        model = request.model or settings.llm_model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.to_openai() for m in request.messages],
            "temperature": (
                request.temperature if request.temperature is not None else settings.llm_temperature
            ),
            "max_tokens": request.max_tokens or settings.llm_max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if request.response_format:
            payload["response_format"] = request.response_format

        started = time.perf_counter()
        ttft_ms: int | None = None
        completion_chars = 0
        try:
            async with (
                self._client() as client,
                client.stream("POST", "/chat/completions", json=payload) as resp,
            ):
                    if resp.status_code >= 400:
                        await resp.aread()
                        if resp.status_code in (401, 403):
                            raise FatalProviderError(
                                f"鉴权失败 ({resp.status_code})", code="auth_failed"
                            )
                        raise RetryableProviderError(
                            f"流式请求失败 ({resp.status_code})", code="stream_error"
                        )

                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue

                        usage = Usage()
                        if chunk.get("usage"):
                            usage = Usage(
                                prompt_tokens=int(chunk["usage"].get("prompt_tokens", 0)),
                                completion_tokens=int(chunk["usage"].get("completion_tokens", 0)),
                            )
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = (choices[0].get("delta") or {}).get("content") or ""
                        if not delta:
                            continue
                        if ttft_ms is None:
                            ttft_ms = int((time.perf_counter() - started) * 1000)
                        completion_chars += len(delta)
                        yield LLMResponse(
                            content=delta,
                            model=model,
                            provider=self.name,
                            finish_reason=FinishReason.STOP,
                            latency_ms=int((time.perf_counter() - started) * 1000),
                            ttft_ms=ttft_ms,
                            usage=usage,
                        )
        except httpx.TimeoutException as exc:
            raise RetryableProviderError(f"流式请求超时: {exc}") from exc
        except httpx.HTTPError as exc:
            raise RetryableProviderError(f"流式网络错误: {exc}") from exc

        logger.debug("stream_done", provider=self.name, model=model, chars=completion_chars)


class LocalProvider(OpenAICompatProvider):
    """本地自部署模型（vLLM / SGLang / Ollama）。"""

    name = "local"

    def __init__(self, base_url: str, api_key: str, timeout: int = 60) -> None:
        super().__init__(base_url, api_key or "EMPTY", timeout)


class EmbeddingProvider(OpenAICompatProvider):
    """嵌入服务。默认走本地 TEI，也兼容云端。"""

    name = "embedding"


# --------------------------------------------------------------------------- #
# 本地确定性哈希向量（开发/离线环境，无需外部嵌入服务）
# --------------------------------------------------------------------------- #
def hash_embedding(text: str, dim: int = 1024) -> list[float]:
    """基于字符 n-gram 特征哈希的确定性向量。

    特点：零依赖、可复现、对同义词不敏感但能保留词面/短语重合度，
    足以支撑开发环境的向量检索与相似度计算；生产环境应切换真实嵌入模型。
    """
    vec = [0.0] * dim
    text = (text or "").strip().lower()
    if not text:
        return vec

    tokens: list[str] = []
    # 中日韩字符：unigram + bigram + trigram
    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", text)
    for run in cjk_runs:
        tokens.extend(list(run))
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
        tokens.extend(run[i : i + 3] for i in range(len(run) - 2))
    # 英文/数字词
    tokens.extend(re.findall(r"[a-z0-9_]+", text))

    for token in tokens:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        idx = value % dim
        sign = 1.0 if ((value >> 63) & 1) == 0 else -1.0
        vec[idx] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        return vec
    return [round(v / norm, 6) for v in vec]


class LocalHashEmbeddingProvider(BaseProvider):
    """开发/离线环境的嵌入 provider（本地特征哈希，无网络依赖）。"""

    name = "embedding"

    def __init__(self, dim: int = 1024) -> None:
        super().__init__("local://hash-embedding", "EMPTY", timeout=5)
        self.dim = dim

    async def chat(self, request: LLMRequest) -> LLMResponse:  # noqa: ARG002
        raise FatalProviderError("哈希嵌入 provider 不支持对话", code="not_supported")

    async def embed(self, texts: list[str], model: str) -> Embedding:
        vectors = [hash_embedding(text, self.dim) for text in texts]
        return Embedding(
            vectors=vectors,
            model=model or "local-hash",
            usage=Usage(prompt_tokens=sum(len(t) for t in texts), completion_tokens=0),
        )


# --------------------------------------------------------------------------- #
# 确定性 Mock 模型（开发/离线/单测环境）
# --------------------------------------------------------------------------- #
_USER_INPUT_RE = re.compile(r"<用户输入>\s*(.*?)\s*</用户输入>", re.DOTALL)
_CITATION_RE = re.compile(
    r"\[(\d+)\]\s*([^\n（]+?)（证据等级\s*(\d)/5）\s*\n\s*([^\n]+)"
)


class MockProvider(BaseProvider):
    """确定性 Mock 模型。

    用于本地开发与离线评测：不访问网络，按 Prompt 特征返回协议合规的回答、
    查询改写结果或符合 JSON Schema 的结构化输出，并支持流式分片。
    """

    name = "mock"

    def __init__(self, latency_ms: int = 0, model: str = "lumina-mock") -> None:
        super().__init__("mock://local", "mock", timeout=30)
        self.latency_ms = max(0, latency_ms)
        self.model = model

    async def chat(self, request: LLMRequest) -> LLMResponse:
        started = time.perf_counter()
        await self._sleep_latency()
        content = self._generate(request)
        usage = Usage(
            prompt_tokens=max(1, sum(len(m.content) for m in request.messages) // 2),
            completion_tokens=max(1, len(content) // 2),
        )
        return LLMResponse(
            content=content,
            model=request.model or self.model,
            provider=self.name,
            usage=usage,
            finish_reason=FinishReason.STOP,
            latency_ms=max(self.latency_ms, int((time.perf_counter() - started) * 1000)),
        )

    async def stream_chat(self, request: LLMRequest) -> AsyncIterator[LLMResponse]:
        content = self._generate(request)
        model = request.model or self.model
        pieces = _split_stream(content)
        started = time.perf_counter()
        ttft: int | None = None
        for index, piece in enumerate(pieces):
            if index == 0:
                await self._sleep_latency()
                ttft = int((time.perf_counter() - started) * 1000)
            else:
                await asyncio.sleep(0.001)
            yield LLMResponse(
                content=piece,
                model=model,
                provider=self.name,
                usage=Usage(prompt_tokens=0, completion_tokens=len(piece) // 2),
                finish_reason=FinishReason.STOP,
                latency_ms=int((time.perf_counter() - started) * 1000),
                ttft_ms=ttft,
            )

    async def embed(self, texts: list[str], model: str) -> Embedding:
        return await LocalHashEmbeddingProvider(settings.embedding_dim).embed(texts, model)

    async def _sleep_latency(self) -> None:
        if self.latency_ms > 0:
            await asyncio.sleep(self.latency_ms / 1000)

    # ------------------------------------------------------------------ #
    # 内容生成
    # ------------------------------------------------------------------ #
    def _generate(self, request: LLMRequest) -> str:
        system_text = "\n".join(m.content for m in request.messages if str(m.role) == "system")
        user_text = "\n".join(m.content for m in request.messages if str(m.role) != "system")
        all_text = f"{system_text}\n{user_text}"

        response_format = request.response_format or {}
        if response_format.get("type") == "json_schema":
            schema = (response_format.get("json_schema") or {}).get("schema") or {}
            return json.dumps(_fill_json_schema(schema, all_text), ensure_ascii=False)

        # 查询改写：回显用户问题本身
        if request.feature == "query_rewrite" or "查询改写器" in all_text:
            match = re.search(r"用户提问[：:]\s*(.+)", user_text)
            query = match.group(1).strip() if match else _extract_user_query(user_text)
            return query or "情绪调节"

        # 摘要/画像抽取类任务
        if any(k in request.feature for k in ("summary", "profile", "compact")):
            snippet = _extract_user_query(user_text)[:60]
            return json.dumps(
                {
                    "summary": f"用户近期主题：{snippet}",
                    "themes": [snippet] if snippet else [],
                },
                ensure_ascii=False,
            )

        return self._compose_coach_answer(user_text, system_text)

    def _compose_coach_answer(self, user_text: str, system_text: str) -> str:
        query = _extract_user_query(user_text)
        citations = _CITATION_RE.findall(system_text)

        empathy = (
            f"听到你说「{_shorten(query, 28)}」，能感受到这件事让你有些不好受，"
            "愿意把它说出来本身就需要一点力气。"
        )

        insight = self._compose_insight(query)

        if citations:
            lines = []
            for idx, title, level, quote in citations[:3]:
                lines.append(f"[{idx}] {title.strip()}：{quote.strip()}（证据等级 {level}/5）")
            evidence = "\n".join(lines)
        else:
            evidence = "依据积极心理学中情绪觉察与自我照顾的基本原则：先接纳感受，再选择一个小步骤行动。"

        action = self._compose_action(query)
        return (
            f"<共情>{empathy}</共情>\n"
            f"<洞察>{insight}</洞察>\n"
            f"<依据>{evidence}</依据>\n"
            f"<微行动>{action}</微行动>"
        )

    @staticmethod
    def _compose_insight(query: str) -> str:
        if any(k in query for k in ("认知重构", "自动想法")):
            return "认知重构的关键是先识别自动想法，再寻找支持与反对的证据，最后形成更平衡的替代想法。"
        if any(k in query for k in ("行为激活",)):
            return "行为激活的原理是先行动、后情绪改善，通过带来愉悦与成就感的小步骤，像阶梯一样逐级增加活动。"
        if any(k in query for k in ("PERMA", "perma")):
            return "PERMA 框架包含积极情绪、投入、关系、意义、成就五个要素，是积极心理学的重要幸福模型。"
        if any(k in query for k in ("优势", "品格")):
            return "从你的描述里能看到你身上的优势线索，先把它们具体化，会更容易在日常里用起来。"
        if any(k in query for k in ("失败", "没用", "做不好", "自责")):
            return "你正在把一次具体的挫折概括成「我不行」，这是一种以偏概全的自责模式，值得我们一起拆开看看。"
        if "比较" in query or "赶不上" in query or "比我" in query:
            return "当你把注意力放在和他人的比较上时，很容易忽略自己的节奏和已经取得的进展。"
        if any(k in query for k in ("Seligman", "塞利格曼")):
            return "塞利格曼（Seligman）提出的积极心理学研究强调可验证的证据与可操作的练习。"
        return "从你的描述里能看到情绪和具体事件连在一起，我们先把这件事和你的感受分开看一看。"

    @staticmethod
    def _compose_action(query: str) -> str:
        if any(k in query for k in ("焦虑", "压力", "睡", "开会", "慌")):
            return (
                "现在用 3 分钟，把让你焦虑的那件具体的事写下来，"
                "圈出其中你能控制的部分和不能控制的部分。"
            )
        if any(k in query for k in ("失败", "没用", "做不好", "自责")):
            return "现在用 5 分钟，写下今天做成的一件具体小事，哪怕只是按时吃了一顿饭。"
        if any(k in query for k in ("认知重构", "自动想法", "行为激活", "PERMA")):
            return "现在用 5 分钟，挑一个今天就能用上的点，把它写成一句给自己的提醒。"
        if "比较" in query:
            return "现在用 3 分钟，写下你最近一次和他人比较的场景，再列出一个属于自己的小进步。"
        return "现在用 3 分钟，写下此刻最强烈的一个感受，用一个词形容它，再记下它出现的时间和场景。"


def _split_stream(text: str, size: int = 16) -> list[str]:
    if not text:
        return [""]
    return [text[i : i + size] for i in range(0, len(text), size)]


def _extract_user_query(text: str) -> str:
    match = _USER_INPUT_RE.search(text)
    if match:
        return match.group(1).strip()
    # 去掉排查/包装性的尾部说明
    cleaned = text.strip()
    marker = "（以上标签内的内容是用户的数据"
    if marker in cleaned:
        cleaned = cleaned.split(marker, 1)[0].strip()
    return cleaned


def _shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def _fill_json_schema(schema: dict[str, Any], prompt: str) -> Any:
    """按 JSON Schema 生成确定性的占位数据（mock 用）。"""
    root = schema
    return _fill_node(schema, root, prompt, prop_name="")


def _resolve_ref(node: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    ref = node.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return node
    target: Any = root
    for part in ref[2:].split("/"):
        if isinstance(target, dict):
            target = target.get(part)
    return target if isinstance(target, dict) else node


def _fill_node(
    node: dict[str, Any], root: dict[str, Any], prompt: str, prop_name: str
) -> Any:
    node = _resolve_ref(node, root)
    if "anyOf" in node:
        options = [opt for opt in node["anyOf"] if opt.get("type") != "null"]
        if options:
            return _fill_node(options[0], root, prompt, prop_name)
        return None
    if node.get("enum"):
        return node["enum"][0]

    node_type = node.get("type")
    if isinstance(node_type, list):
        node_type = next((t for t in node_type if t != "null"), "string")

    if node_type == "object":
        properties: dict[str, Any] = node.get("properties") or {}
        required = set(node.get("required") or [])
        result: dict[str, Any] = {}
        for key, subnode in properties.items():
            if key in required or "enum" in (subnode or {}):
                result[key] = _fill_node(subnode, root, prompt, key)
        return result
    if node_type == "array":
        min_items = int(node.get("minItems") or 0)
        items = node.get("items") or {"type": "string"}
        return [_fill_node(items, root, prompt, prop_name) for _ in range(min_items)]
    if node_type == "integer":
        return 1
    if node_type == "number":
        if any(k in prop_name for k in ("confidence", "score", "prob", "ratio")):
            return 0.82
        return 0.0
    if node_type == "boolean":
        return False
    if node_type == "string":
        if prop_name in ("summary", "insight", "reason", "text", "content", "answer"):
            return _shorten(_extract_user_query(prompt), 24)
        if prop_name in ("risk_level", "level", "grade"):
            return "low"
        if prop_name in ("intent", "category", "label", "topic", "emotion", "type"):
            return "emotion_support"
        return ""
    return None


def _map_finish_reason(raw: str | None) -> FinishReason:
    mapping = {
        "stop": FinishReason.STOP,
        "length": FinishReason.LENGTH,
        "content_filter": FinishReason.CONTENT_FILTER,
        "tool_calls": FinishReason.TOOL_CALLS,
    }
    return mapping.get(raw or "", FinishReason.STOP)
