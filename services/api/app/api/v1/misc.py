"""客户端辅助接口：登录与埋点上报。

小程序/H5 客户端启动时会调用：
- POST /v1/auth/wechat：wx.login 的 code 换取 token（本地开发返回开发态 token，
  真正的 code2Session 需要配置微信 appid/secret 后在部署环境接入）；
- POST /v1/track/events：批量埋点上报，服务端记录日志便于 BadCase 归因。
"""

from __future__ import annotations

import hashlib
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.core.logging import get_logger

router = APIRouter()
logger = get_logger(__name__)


class WechatLoginRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    code: str = Field(min_length=1, max_length=256)
    nickname: str | None = None
    avatar_url: str | None = None


class TrackEventItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = Field(min_length=1, max_length=100)
    props: dict[str, Any] = Field(default_factory=dict)
    ts: int | None = None


class TrackEventsRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    events: list[TrackEventItem] = Field(default_factory=list, max_length=200)


@router.post("/auth/wechat")
async def wechat_login(payload: WechatLoginRequest) -> dict[str, Any]:
    """开发态微信登录：不校验 code，签发稳定的本地 token。

    后端当前以 X-User-Id 识别用户（默认 demo-user），该 token 仅用于满足客户端
    登录态存储契约；接入真实微信凭证后可替换为 code2Session + JWT。
    """
    digest = hashlib.sha256(payload.code.encode("utf-8")).hexdigest()[:24]
    logger.info("wechat_login_dev", code_len=len(payload.code), nickname=payload.nickname)
    return {
        "access_token": f"dev_{digest}",
        "expires_in": 7200,
        "token_type": "bearer",
    }


@router.post("/track/events")
async def track_events(payload: TrackEventsRequest) -> dict[str, Any]:
    """批量接收客户端埋点事件（只记日志，不阻塞客户端）。"""
    names = [event.name for event in payload.events]
    logger.info("client_track_events", count=len(names), names=names[:20])
    return {"ok": True, "accepted": len(names)}
