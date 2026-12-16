"""标签体系加载与校验。

标签体系唯一事实来源：packages/labels/taxonomy.yaml
代码里只引用维度名与取值集合，避免散落魔法字符串。
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import yaml

from app.core.config import settings


@lru_cache(maxsize=4)
def _load(path: str) -> dict[str, Any]:
    resolved = settings.resolve_path(path)
    if not resolved.exists():
        return {"version": 0, "dimensions": {}}
    raw = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return {"version": 0, "dimensions": {}}
    return raw


def load_taxonomy() -> dict[str, Any]:
    return _load(settings.effect_taxonomy_path)


def dimension_values(name: str) -> list[str]:
    dims = load_taxonomy().get("dimensions") or {}
    dim = dims.get(name) or {}
    return [str(v) for v in (dim.get("values") or [])]


def is_valid_tag(dimension: str, value: str) -> bool:
    return value in set(dimension_values(dimension))


def clear_cache() -> None:
    """测试/热更新用。"""
    _load.cache_clear()


__all__ = ["clear_cache", "dimension_values", "is_valid_tag", "load_taxonomy"]
