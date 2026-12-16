"""Harness 运行时单例（runner + dispatcher），由 FastAPI lifespan 启停。"""

from __future__ import annotations

from app.harness.queue import TurnDispatcher
from app.harness.runner import TaskRegistry, TurnRunner

_registry = TaskRegistry()
_runner: TurnRunner | None = None
_dispatcher: TurnDispatcher | None = None


def get_runner() -> TurnRunner:
    global _runner
    if _runner is None:
        _runner = TurnRunner(_registry)
    return _runner


def get_dispatcher() -> TurnDispatcher:
    global _dispatcher
    if _dispatcher is None:
        _dispatcher = TurnDispatcher(get_runner())
    return _dispatcher


async def start_runtime() -> None:
    await get_dispatcher().start()


async def stop_runtime() -> None:
    await get_dispatcher().stop()


__all__ = [
    "get_dispatcher",
    "get_runner",
    "start_runtime",
    "stop_runtime",
]
