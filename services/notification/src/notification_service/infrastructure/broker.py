"""Long-lived RabbitMQ connection used by the readiness check (SAD 13.2).

The connection is opened in the background with a capped backoff, so the API starts and
answers `/health/live` while the broker is still coming up; `/health/ready` reports the broker
as failed until the connection is open. Notification publishes nothing (SAD 6.3); the
consumer (`infrastructure.consumer`) opens its own connection through the platform runner.
"""

import asyncio
import contextlib

from aio_pika.abc import AbstractRobustConnection

from platform_lib.logs import get_logger
from platform_lib.topology import connect

logger = get_logger(__name__)

INITIAL_BACKOFF_S = 1.0
MAX_BACKOFF_S = 30.0


class BrokerConnection:
    def __init__(self, url: str | None) -> None:
        self._url = url
        self._task: asyncio.Task[None] | None = None
        self.connection: AbstractRobustConnection | None = None

    def start(self) -> None:
        if not self._url:
            logger.warning("broker_url_missing")
            return
        self._task = asyncio.create_task(self._connect_loop())

    async def _connect_loop(self) -> None:
        delay = INITIAL_BACKOFF_S
        while self.connection is None:
            try:
                self.connection = await connect(self._url)  # type: ignore[arg-type]
                logger.info("broker_connected")
            except Exception as exc:  # retried until the broker is reachable
                logger.warning("broker_connect_failed", error=type(exc).__name__, retry_s=delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, MAX_BACKOFF_S)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self.connection is not None:
            await self.connection.close()
            self.connection = None
