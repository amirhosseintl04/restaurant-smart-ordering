"""Long-lived RabbitMQ connection of the API process, used by the readiness check (SAD 13.2).

The API process does not publish (the outbox relay does, ADR-10); it keeps one robust
connection so `/health/ready` reports broker reachability. If the broker is down at start-up
the process still starts, reports `broker: failed`, and keeps retrying in the background.
"""

import asyncio
from collections.abc import Awaitable, Callable

import aio_pika
from aio_pika.abc import AbstractRobustConnection

from platform_lib.logs import get_logger

Connect = Callable[[str], Awaitable[AbstractRobustConnection]]
RETRY_INTERVAL_S = 5.0

logger = get_logger(__name__)


async def _connect_robust(url: str) -> AbstractRobustConnection:
    return await aio_pika.connect_robust(url)


class BrokerConnection:
    def __init__(
        self, url: str | None, connect: Connect | None = None, retry_s: float = RETRY_INTERVAL_S
    ) -> None:
        self._url = url
        self._connect = connect or _connect_robust
        self._retry_s = retry_s
        self._connection: AbstractRobustConnection | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def connection(self) -> AbstractRobustConnection | None:
        return self._connection

    async def _connect_until_open(self) -> None:
        assert self._url is not None
        while self._connection is None:
            try:
                self._connection = await self._connect(self._url)
                logger.info("broker_connected")
            except Exception as exc:  # broker down or misconfigured; readiness shows it
                logger.warning("broker_connect_failed", error=type(exc).__name__)
                await asyncio.sleep(self._retry_s)

    async def start(self) -> None:
        if not self._url:
            logger.warning("broker_url_missing")
            return
        self._task = asyncio.create_task(self._connect_until_open())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._connection is not None:
            await self._connection.close()
            self._connection = None
