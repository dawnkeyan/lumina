"""异步 Turn 分发：Redis list 队列 + 原子认领 + 进程内回退。

- 入队：LPUSH lumina:harness:turns {turn_id}
- 消费：BRPOP 取出后交给 runner.execute；runner 内部通过
  `SELECT ... FOR UPDATE` + 状态机完成原子认领（pending -> running），
  重复投递或并发消费不会把同一个 Turn 执行两次。
- Redis 不可用：API 层回退为 asyncio.create_task 在进程内执行，
  保证本地开发/演示不中断。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.harness.runner import TurnRunner

logger = get_logger(__name__)


class TurnDispatcher:
    def __init__(self, runner: TurnRunner) -> None:
        self.runner = runner
        self._task: asyncio.Task[None] | None = None
        self._redis: Any | None = None
        self._semaphore = asyncio.Semaphore(max(1, settings.harness_worker_concurrency))
        self._running: set[asyncio.Task[Any]] = set()

    async def start(self) -> None:
        if not settings.harness_queue_enabled:
            return
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="harness-dispatcher")
            logger.info("harness_dispatcher_started")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        for task in list(self._running):
            task.cancel()
        if self._running:
            await asyncio.gather(*self._running, return_exceptions=True)
        if self._redis is not None:
            with suppress(Exception):
                await self._redis.aclose()
            self._redis = None

    async def _client(self) -> Any:
        if self._redis is None:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                socket_connect_timeout=1,
                socket_timeout=2,
            )
        return self._redis

    async def enqueue(
        self,
        turn_id: str,
        *,
        resume: bool = False,
        timeout_seconds: int | None = None,
    ) -> bool:
        if not settings.harness_queue_enabled:
            return False
        try:
            client = await self._client()
            await client.lpush(
                settings.harness_queue_key,
                json.dumps(
                    {
                        "turn_id": turn_id,
                        "resume": resume,
                        "timeout_seconds": timeout_seconds,
                    },
                    ensure_ascii=False,
                ),
            )
            return True
        except Exception as exc:
            logger.warning("harness_enqueue_failed", turn_id=turn_id, error=str(exc))
            self._redis = None
            return False

    async def _loop(self) -> None:
        while True:
            try:
                client = await self._client()
                item = await client.brpop(settings.harness_queue_key, timeout=1)
                if item is None:
                    continue
                _, raw = item
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning("harness_queue_bad_payload", raw=str(raw)[:200])
                    continue
                turn_id = data.get("turn_id")
                if not turn_id:
                    continue
                task = asyncio.create_task(
                    self._handle(
                        str(turn_id),
                        resume=bool(data.get("resume")),
                        timeout_seconds=data.get("timeout_seconds"),
                    )
                )
                self._running.add(task)
                task.add_done_callback(self._running.discard)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("harness_dispatcher_error", error=str(exc))
                self._redis = None
                await asyncio.sleep(2.0)

    async def _handle(
        self,
        turn_id: str,
        *,
        resume: bool = False,
        timeout_seconds: int | None = None,
    ) -> None:
        async with self._semaphore:
            try:
                await self.runner.execute(
                    turn_id, resume=resume, timeout_seconds=timeout_seconds
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("harness_dispatch_failed", turn_id=turn_id)
