"""Harness 短 ID 生成（带类型前缀，便于日志与排障识别）。"""

from __future__ import annotations

import uuid


def new_id(prefix: str) -> str:
    """生成形如 `t_3f9a1c2b4d5e6f70` 的短 ID。"""
    return f"{prefix}_{uuid.uuid4().hex[:16]}"
