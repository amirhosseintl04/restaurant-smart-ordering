"""Broker adapters of the API process (SAD 6.3, 7.3, 13.2).

`BrokerConnection` is the long-lived connection the readiness check looks at; it is opened in
the background with a capped backoff, so the API answers `/health/live` while RabbitMQ is
still starting.

`BackgroundConsumer` runs the platform consumer runner (`platform_lib.consumer.run_consumer`)
as a task of the API process, because the Compose block runs only uvicorn. If the runner
cannot start (broker down) it is restarted with the same backoff; `stop` sets the runner's
stop event, which lets the message in progress finish and closes its connection.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from aio_pika.abc import AbstractRobustConnection

from platform_lib.lifecycle import wait_or_stop
from platform_lib.logs import get_logger
from platform_lib.topology import connect

logger = get_logger(__name__)

INITIAL_BACKOFF_S = 1.0
MAX_BACKOFF_S = 30.0
# The runner waits up to 30 s for the message in progress; a little more before cancelling.
STOP_TIMEOUT_S = 35.0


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


ConsumerRun = Callable[[asyncio.Event], Awaitable[None]]


class BackgroundConsumer:
    """Keeps `run(stop)` running until `stop()` is called."""

    def __init__(
        self,
        run: ConsumerRun,
        *,
        initial_backoff_s: float = INITIAL_BACKOFF_S,
        max_backoff_s: float = MAX_BACKOFF_S,
        stop_timeout_s: float = STOP_TIMEOUT_S,
    ) -> None:
        self._run = run
        self._initial_backoff_s = initial_backoff_s
        self._max_backoff_s = max_backoff_s
        self._stop_timeout_s = stop_timeout_s
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._supervise(), name="analytics-consumer")

    async def _supervise(self) -> None:
        delay = self._initial_backoff_s
        while not self._stop.is_set():
            try:
                await self._run(self._stop)
            except Exception as exc:  # restarted until stopped; messages stay in the queue
                logger.warning(
                    "consumer_start_failed",
                    error=f"{type(exc).__name__}: {exc}",
                    retry_s=delay,
                )
                await wait_or_stop(self._stop, delay)
                delay = min(delay * 2, self._max_backoff_s)

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stop.set()
        try:
            await asyncio.wait_for(self._task, timeout=self._stop_timeout_s)
        except TimeoutError:
            logger.error("consumer_stop_timeout", timeout_s=self._stop_timeout_s)
        except Exception as exc:  # noqa: BLE001 - shutdown must not fail on a runner error
            logger.error("consumer_stop_failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            self._task = None
