"""Harness 运行态控制异常。

这些异常不走 AppError 体系：它们用于在步骤执行内部「主动打断」编排循环，
由 runner 捕获后负责状态流转与事件落库。
"""

from __future__ import annotations

from typing import Any


class TurnCancelledError(Exception):
    """执行过程中检测到取消信号。"""


class TurnTimedOutError(Exception):
    """执行超过 deadline。"""


class PauseTurn(Exception):
    """主动挂起 Turn（等待人工审核或外部工具异步结果）。

    挂起时 runner 会把状态切到 waiting_human / waiting_tool 并保存当前步骤的检查点，
    后续通过 resume / human-decision 接口继续执行该步骤。
    """

    def __init__(
        self,
        status: str = "waiting_human",
        *,
        reason: str = "",
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.status = status
        self.reason = reason
        self.payload = payload or {}
        super().__init__(reason or status)
