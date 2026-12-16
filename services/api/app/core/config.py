"""应用配置。

所有配置通过环境变量注入，禁止在代码中硬编码常量型配置。
使用 pydantic-settings 以获得类型校验 + 单例缓存。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# 逗号分隔的环境变量列表。
#
# 必须加 NoDecode：pydantic-settings 默认会把 list 等复杂字段当作 JSON 来解析环境变量的值，
# 所以 `LLM_FALLBACK_MODELS=qwen-turbo,deepseek-chat` 会直接报
# "error parsing value for field ... from source DotEnvSettingsSource"，
# 服务在启动阶段就崩了——而且这个报错发生在字段校验器之前，_split_csv 根本没机会跑。
#
# NoDecode 让环境变量保持原始字符串，再由下面的 _split_csv 校验器按逗号切分。
# 这样两种写法都支持：逗号分隔（推荐，可读性好）与 JSON 数组。
CsvList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # 后加载的文件优先级更高：仓库根的 .env 存放容器/团队默认值，
        # .env.local 存放本机开发覆盖项（host 端口、mock provider 等），且已被 gitignore。
        env_file=("../../.env", "../../.env.local", ".env", ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---------- 应用 ----------
    app_name: str = "lumina"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    debug: bool = False
    log_level: str = "INFO"
    log_format: Literal["console", "json"] = "console"
    timezone: str = "Asia/Shanghai"

    # ---------- 数据层 ----------
    database_url: str = "postgresql+psycopg://lumina:lumina@localhost:5432/lumina"
    postgres_pool_size: int = 20
    postgres_max_overflow: int = 10
    db_echo: bool = False

    redis_url: str = "redis://localhost:6379/0"
    redis_cache_ttl: int = 300
    redis_session_ttl: int = 86400

    # ---------- 向量与检索 ----------
    pgvector_table: str = "kb_chunks"
    embedding_dim: int = 1024
    embedding_batch_size: int = 32
    # local=调用 EMBEDDING_BASE_URL 指向的 OpenAI 兼容服务；mock=本地确定性哈希向量（开发/离线）
    embedding_provider: str = "local"
    embedding_base_url: str = "http://localhost:8001/v1"
    embedding_api_key: str = "EMPTY"
    embedding_model: str = "BAAI/bge-m3"

    search_backend: Literal["elasticsearch", "quickwit", "none"] = "elasticsearch"
    elasticsearch_url: str = "http://localhost:9200"
    elasticsearch_index: str = "lumina-kb"
    quickwit_url: str = "http://localhost:6333"
    rerank_enabled: bool = True
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    rerank_base_url: str = "http://localhost:8002"
    rerank_top_n: int = 5
    retrieval_top_k: int = 8
    retrieval_candidate_k: int = 40
    rrf_k: int = 60
    hnsw_ef_search: int = 200

    # ---------- 模型网关 ----------
    llm_provider: str = "openai"
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_api_key: str = ""
    llm_model: str = "qwen-plus"
    llm_temperature: float = 0.7
    llm_max_tokens: int = 2048
    llm_timeout: int = 60
    llm_max_retries: int = 3
    llm_fallback_models: CsvList = Field(default_factory=list)
    llm_reasoning_model: str = ""
    llm_reasoning_temperature: float = 0.3
    llm_local_enabled: bool = False
    llm_local_base_url: str = "http://localhost:8003/v1"
    llm_local_api_key: str = "EMPTY"
    llm_local_model: str = "lumina-intent-lora"
    # 开发/离线环境使用的确定性 Mock 模型（零网络依赖，支持流式与结构化输出）。
    # 生产环境保持 false，仅作为降级链最后一环启用。
    llm_mock_enabled: bool = False
    llm_mock_latency_ms: int = 0

    # ---------- ModelScope（魔搭）----------
    # 用于拉取基座模型 / 推送微调产物 / vLLM 直接从魔搭加载权重
    # Token 在 https://modelscope.cn 右上角头像 → 访问令牌 获取
    modelscope_token: str = ""
    modelscope_endpoint: str = "https://www.modelscope.cn/api/v1"
    modelscope_cache_dir: str = "~/.cache/modelscope"
    # 微调产物在魔搭上的模型仓库 ID（形如 组织名/模型名）
    modelscope_repo_id: str = ""
    # 本地推理服务的模型来源：modelscope 表示从魔搭拉权重，其余走本地目录
    local_model_source: Literal["modelscope", "local", "huggingface"] = "modelscope"
    local_model_id: str = "Qwen/Qwen2.5-1.5B-Instruct"

    # 语义缓存
    semantic_cache_enabled: bool = True
    semantic_cache_threshold: float = 0.95
    semantic_cache_ttl: int = 1800

    # 成本护栏
    llm_daily_budget_cny: float = 200.0
    llm_user_daily_budget_cny: float = 5.0
    llm_max_attempts: int = 3

    # ---------- Prompt ----------
    prompt_dir: str = "packages/prompts"

    # ---------- 安全 ----------
    jwt_secret: str = "dev-only-secret-change-me"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 24 * 7
    cors_origins: CsvList = Field(default_factory=list)
    rate_limit_per_min: int = 60
    safety_crisis_detection: bool = True
    safety_crisis_keywords: CsvList = Field(
        default_factory=lambda: [
            "自杀",
            "自残",
            "轻生",
            "不想活",
            "结束生命",
            "伤害自己",
            "活不下去",
        ]
    )
    safety_crisis_hotline: str = "全国心理援助热线 12356"

    # ---------- 观测 ----------
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = "http://localhost:4317"
    prometheus_enabled: bool = True
    langfuse_host: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""

    # ---------- Agent Harness ----------
    harness_default_timeout_seconds: int = 120
    harness_max_retries: int = 2
    # 异步 Turn 通过 Redis 队列分发；不可用时回退进程内后台任务
    harness_queue_enabled: bool = True
    harness_queue_key: str = "lumina:harness:turns"
    harness_worker_concurrency: int = 4
    harness_sse_poll_interval_ms: int = 80
    harness_sse_heartbeat_seconds: float = 10.0

    # ---------- LLM 效果工程化 ----------
    effect_taxonomy_path: str = "packages/labels/taxonomy.yaml"
    effect_similar_cases_dataset: str = "packages/datasets/similar_cases/cases.jsonl"
    effect_assessment_dataset: str = "packages/datasets/effect/assessment_cases.jsonl"
    effect_similar_cases_top_k: int = 2
    effect_similar_cases_min_similarity: float = 0.05
    effect_structured_llm_enabled: bool = True
    effect_hitl_confidence_threshold: float = 0.55
    effect_sft_min_confidence: float = 0.8
    effect_sft_export_path: str = "packages/datasets/sft/coach_sft.jsonl"

    # ---------- Java MCP 业务服务 ----------
    mcp_business_enabled: bool = False
    mcp_business_url: str = "http://localhost:8090/mcp"
    mcp_business_timeout_seconds: float = 5.0

    # ---------- 评测 ----------
    eval_dataset_dir: str = "packages/datasets/golden"
    eval_batch_size: int = 20
    eval_concurrency: int = 4
    eval_fail_threshold: float = 0.15

    @field_validator("cors_origins", "llm_fallback_models", "safety_crisis_keywords", mode="before")
    @classmethod
    def _split_csv(cls, v: object) -> object:
        """把逗号分隔的字符串转成列表。

        配合 NoDecode 使用：环境变量里的值会以原始字符串到达这里，
        由本校验器负责切分，因此不需要用户把列表写成 JSON 数组。
        """
        if isinstance(v, str):
            text = v.strip()
            if text.startswith("["):
                # 兼容 JSON 数组写法
                return v
            return [item.strip() for item in text.split(",") if item.strip()]
        return v

    @property
    def repo_root(self) -> Path:
        """仓库根目录（本文件位于 services/api/app/core/config.py）。"""
        return Path(__file__).resolve().parents[4]

    def resolve_path(self, value: str | Path) -> Path:
        """解析相对路径：优先当前目录（已存在则用），其次仓库根目录。

        这样无论从仓库根还是 services/api 目录启动，都能找到 prompts/knowledge/datasets。
        """
        path = Path(value).expanduser()
        if path.is_absolute():
            return path
        if path.exists():
            return path.resolve()
        return (self.repo_root / path).resolve()

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def effective_llm_fallbacks(self) -> list[str]:
        """降级链 = 主模型 -> 备用模型 -> 本地模型。"""
        chain = [self.llm_model, *self.llm_fallback_models]
        if self.llm_local_enabled and self.llm_local_model:
            chain.append(self.llm_local_model)
        # 去重且保持顺序
        seen: set[str] = set()
        unique: list[str] = []
        for model in chain:
            if model and model not in seen:
                seen.add(model)
                unique.append(model)
        return unique


@lru_cache
def get_settings() -> Settings:
    """配置单例。测试中用 get_settings.cache_clear() 重置。"""
    return Settings()


settings = get_settings()
