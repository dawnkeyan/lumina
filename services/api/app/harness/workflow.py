"""Workflow 协议：把业务编排从通用 Harness 中解耦。

Harness 只关心「有哪几个步骤、状态如何流转、检查点怎么存」，
具体每一步做什么由业务 Workflow 实现（例如 CoachWorkflow）。

约定：
- 节点内部只读写 state dict，不直接操作 turn/message 表；
- 步骤失败抛异常即可，runner 负责重试/终态；
- 需要人工审核或外部异步结果时抛 PauseTurn，resume 后重跑该步骤。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from app.core.errors import ValidationError
from app.harness.state_machine import TurnEventType

EmitFn = Callable[[TurnEventType | str, dict[str, Any] | None], Awaitable[Any]]


@dataclass(slots=True)
class WorkflowContext:
    turn_id: str
    session_id: str
    workspace_id: str
    user_id: str
    input: dict[str, Any]
    emit: EmitFn


class Workflow(Protocol):
    name: str

    async def initial_state(self, ctx: WorkflowContext) -> dict[str, Any]:
        """根据 Turn 输入构造初始状态（可加载历史/上下文）。"""

    def first_step(self, state: dict[str, Any]) -> str:
        """首个步骤名。"""

    def next_step(self, step: str, state: dict[str, Any]) -> str | None:
        """当前步骤完成后的下一步；None 表示流程结束。"""

    async def run_step(
        self, step: str, state: dict[str, Any], ctx: WorkflowContext
    ) -> dict[str, Any]:
        """执行一个步骤，返回更新后的状态。"""

    def build_output(self, state: dict[str, Any]) -> dict[str, Any]:
        """把最终状态收敛为对外输出（写入 turn.output / assistant message）。"""


def get_workflow(name: str = "coach") -> Workflow:
    key = (name or "coach").strip()
    if key in {"coach", "coach_v1", "default"}:
        from app.agents.coach_workflow import CoachWorkflow

        return CoachWorkflow()
    raise ValidationError(f"未知的 workflow：{name}")


__all__ = ["Workflow", "WorkflowContext", "get_workflow"]
