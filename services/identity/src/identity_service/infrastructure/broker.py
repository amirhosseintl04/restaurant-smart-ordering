"""Long-lived RabbitMQ connection used by the readiness check (SAD 13.2).

The first connection attempt runs in the background and retries, so the API starts even
while the broker is down; `/health/ready` reports `broker: failed` until it connects. Once
connected, aio-pika's robust connection reconnects by itself.
"""

import asyncio
import contextlib

from aio_pika.abc import AbstractRobustConnection

from platform_lib.logs import get_logger
from platform_lib.topology import connect

logger = get_logger(__name__)

DEFAULT_RETRY_DELAY_S = 5.0


class BrokerConnection:
    def __init__(self, url: str | None, retry_delay_s: float = DEFAULT_RETRY_DELAY_S) -> None:
        self._url = url
        self._retry_delay_s = retry_delay_s
        self._connection: AbstractRobustConnection | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def connection(self) -> AbstractRobustConnection | None:
        return self._connection

    async def start(self) -> None:
        if not self._url:
            logger.warning("broker_url_missing")
            return
        self._task = asyncio.create_task(self._connect_until_success(self._url))

    async def _connect_until_success(self, url: str) -> None:
        while True:
            try:
                self._connection = await connect(url)
            except Exception as exc:  # broker not up yet; readiness reports it
                logger.warning("broker_connect_failed", error=type(exc).__name__)
                await asyncio.sleep(self._retry_delay_s)
            else:
                logger.info("broker_connected")
                return

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._connection is not None:
            await self._connection.close()
            self._connection = None
