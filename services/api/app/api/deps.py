"""API 公共依赖。"""

from __future__ import annotations

from fastapi import Header


async def get_user_id(
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> str:
    """解析当前用户。

    本地/演示环境默认 demo-user；多用户联调可通过 X-User-Id 覆盖，
    后续接入真实鉴权时只需在这里换成 JWT 解析。
    """
    value = (x_user_id or "").strip()
    if value and len(value) <= 64:
        return value
    return "demo-user"


__all__ = ["get_user_id"]
