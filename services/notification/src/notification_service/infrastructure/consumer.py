"""Background consumer of `notification.q` inside the API process (SAD 7.3, 10.4; F1-16).

The Compose block runs only the uvicorn command, so the app's lifespan starts this worker.
It calls the platform runner `run_consumer`, which validates each envelope, runs the handler
inside `process_once`, and on failure republishes to the retry queue with publisher confirms
before acking (F1-17). This module adds only what the runner leaves to the process:

- restart with a capped backoff when the runner fails, e.g. the broker is not up yet at
  start (`connect_robust` reconnects by itself only once a first connection exists);
- a clean stop: `stop()` sets the runner's stop event, so the message in progress finishes
  and the connection closes, returning unacked messages to the queue.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from platform_lib.consumer import SHUTDOWN_GRACE_SECONDS, run_consumer
from platform_lib.logs import get_logger
from platform_lib.outbox import EventHandler, ProcessedEventMixin
from platform_lib.settings import ServiceSettings

logger = get_logger(__name__)

INITIAL_BACKOFF_S = 1.0
MAX_BACKOFF_S = 30.0
# The runner itself waits up to SHUTDOWN_GRACE_SECONDS for the message in progress.
STOP_TIMEOUT_S = SHUTDOWN_GRACE_SECONDS + 5.0

Runner = Callable[..., Awaitable[None]]


class ConsumerWorker:
    def __init__(
        self,
        settings: ServiceSettings,
        sessions: async_sessionmaker[AsyncSession],
        processed_model: type[ProcessedEventMixin],
        handlers: Mapping[str, EventHandler],
        *,
        runner: Runner = run_consumer,
        initial_backoff_s: float = INITIAL_BACKOFF_S,
        max_backoff_s: float = MAX_BACKOFF_S,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._model = processed_model
        self._handlers = dict(handlers)
        self._runner = runner
        self._initial_backoff_s = initial_backoff_s
        self._max_backoff_s = max_backoff_s
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if not self._settings.rabbitmq_url:
            logger.warning("broker_url_missing", component="consumer")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="notification-consumer")

    async def _run(self) -> None:
        delay = self._initial_backoff_s
        while not self._stop.is_set():
            try:
                await self._runner(
                    self._settings,
                    self._sessions,
                    self._model,
                    self._handlers,
                    stop=self._stop,
                )
            except Exception as exc:  # restarted until stop() is called
                logger.warning("consumer_failed", error=type(exc).__name__, retry_s=delay)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                delay = min(delay * 2, self._max_backoff_s)
            else:
                delay = self._initial_backoff_s

    async def stop(self, timeout_s: float = STOP_TIMEOUT_S) -> None:
        """Ask the runner to stop and wait for it; cancel it only if it overruns `timeout_s`."""
        self._stop.set()
        if self._task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=timeout_s)
        except TimeoutError:
            logger.error("consumer_stop_timeout", timeout_s=timeout_s)
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        except asyncio.CancelledError:
            self._task.cancel()
            raise
        finally:
            self._task = None
