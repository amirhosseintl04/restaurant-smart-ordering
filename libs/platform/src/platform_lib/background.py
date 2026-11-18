"""Background work inside a service's web process (F1-29, F1-37; SAD 6.3, 13.2, ADR-10).

Each Compose block runs only uvicorn, so the long-running broker work of a service lives in
its app lifespan as asyncio tasks:

- `BrokerConnection`: the long-lived connection the readiness check looks at. The first
  connect runs in the background with a capped backoff, so the API answers `/health/live`
  while RabbitMQ is still starting and `/health/ready` reports `broker: failed` until it is
  open; afterwards aio-pika's robust connection reconnects by itself.
- `Supervisor`: keeps `run(stop)` running, restarts it with a capped backoff when it fails
  (e.g. the broker is not up yet: `connect_robust` reconnects only once a first connection
  exists) and stops it cleanly. `consumer_supervisor` wraps `run_consumer` (consuming
  services) and `relay_supervisor` wraps `run_relay` (publishing services).
- `background_lifespan`: starts the given components, and on shutdown stops them in reverse
  order and disposes the given engines.

Pool budget (F1-10): the consumer gets sessions of a one-connection engine
(`create_worker_engine`) and `run_relay` opens its own one-connection engine per run, so each
supervisor holds at most one database connection beside the API pool.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from typing import Protocol

from aio_pika.abc import AbstractRobustConnection
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from platform_lib import topology
from platform_lib.consumer import SHUTDOWN_GRACE_SECONDS, run_consumer
from platform_lib.lifecycle import wait_or_stop
from platform_lib.logs import get_logger
from platform_lib.outbox import EventHandler, ProcessedEventMixin
from platform_lib.relay import run_relay
from platform_lib.settings import ServiceSettings

logger = get_logger(__name__)

INITIAL_BACKOFF_S = 1.0
MAX_BACKOFF_S = 30.0
# The consumer waits up to SHUTDOWN_GRACE_SECONDS for the message in progress; a little more.
STOP_TIMEOUT_S = SHUTDOWN_GRACE_SECONDS + 5.0

Connect = Callable[[str], Awaitable[AbstractRobustConnection]]
Run = Callable[[asyncio.Event], Awaitable[None]]


def next_backoff(delay: float, max_backoff_s: float) -> float:
    """The doubling, capped wait after another failed attempt."""
    return min(delay * 2, max_backoff_s)


class BackgroundComponent(Protocol):
    def start(self) -> None:
        """Schedule the work on the running loop and return at once."""

    async def stop(self) -> None:
        """Stop the work and release its resources; a no-op when never started."""


class BrokerConnection:
    """Long-lived RabbitMQ connection of the web process, used by the readiness check."""

    def __init__(
        self,
        url: str | None,
        *,
        connect: Connect = topology.connect,
        initial_backoff_s: float = INITIAL_BACKOFF_S,
        max_backoff_s: float = MAX_BACKOFF_S,
    ) -> None:
        self._url = url
        self._connect = connect
        self._initial_backoff_s = initial_backoff_s
        self._max_backoff_s = max_backoff_s
        self._task: asyncio.Task[None] | None = None
        self.connection: AbstractRobustConnection | None = None

    def start(self) -> None:
        if not self._url:
            logger.warning("broker_url_missing", component="readiness")
            return
        self._task = asyncio.create_task(self._connect_loop(self._url), name="broker-connect")

    async def _connect_loop(self, url: str) -> None:
        delay = self._initial_backoff_s
        while self.connection is None:
            try:
                self.connection = await self._connect(url)
            except Exception as exc:  # noqa: BLE001 - retried until the broker is reachable
                logger.warning("broker_connect_failed", error=type(exc).__name__, retry_s=delay)
                await asyncio.sleep(delay)
                delay = next_backoff(delay, self._max_backoff_s)
            else:
                logger.info("broker_connected")

    def check(self) -> Callable[[], Awaitable[bool]]:
        """Readiness check for `create_app(readiness_checks={"broker": ...})`."""
        return topology.broker_check(lambda: self.connection)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self.connection is not None:
            connection, self.connection = self.connection, None
            with contextlib.suppress(Exception):
                await connection.close()


class Supervisor:
    """Keeps `run(stop)` running as a background task until `stop()` is called.

    `run` must return soon after the event it is given is set. A failure is logged and `run`
    is started again after a doubling backoff capped at `max_backoff_s`; a run that returns
    without being asked to waits the initial backoff before the restart.
    """

    def __init__(
        self,
        name: str,
        run: Run,
        *,
        enabled: bool = True,
        initial_backoff_s: float = INITIAL_BACKOFF_S,
        max_backoff_s: float = MAX_BACKOFF_S,
        stop_timeout_s: float = STOP_TIMEOUT_S,
    ) -> None:
        self.name = name
        self._run = run
        self._enabled = enabled
        self._initial_backoff_s = initial_backoff_s
        self._max_backoff_s = max_backoff_s
        self._stop_timeout_s = stop_timeout_s
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if not self._enabled:
            logger.warning("background_task_disabled", component=self.name)
            return
        if self.running:
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._supervise(), name=self.name)

    async def _supervise(self) -> None:
        delay = self._initial_backoff_s
        while not self._stop.is_set():
            try:
                await self._run(self._stop)
            except Exception as exc:  # noqa: BLE001 - restarted until stop() is called
                logger.warning(
                    "background_task_failed",
                    component=self.name,
                    error=f"{type(exc).__name__}: {exc}",
                    retry_s=delay,
                )
                await wait_or_stop(self._stop, delay)
                delay = next_backoff(delay, self._max_backoff_s)
            else:
                if not self._stop.is_set():
                    logger.warning("background_task_returned", component=self.name)
                    await wait_or_stop(self._stop, self._initial_backoff_s)
                delay = self._initial_backoff_s

    async def stop(self) -> None:
        """Set the stop event and wait for `run`; cancel it only if it overruns the timeout."""
        self._stop.set()
        task, self._task = self._task, None
        if task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=self._stop_timeout_s)
        except TimeoutError:
            logger.error(
                "background_task_stop_timeout", component=self.name, timeout_s=self._stop_timeout_s
            )
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        except asyncio.CancelledError:
            task.cancel()
            raise


ConsumerRunner = Callable[..., Awaitable[None]]
RelayRunner = Callable[..., Awaitable[None]]


def consumer_supervisor(
    settings: ServiceSettings,
    sessions: async_sessionmaker[AsyncSession],
    processed_model: type[ProcessedEventMixin],
    handlers: Mapping[str, EventHandler],
    *,
    runner: ConsumerRunner = run_consumer,
    **options: float,
) -> Supervisor:
    """Supervised `run_consumer` of the service queue; pass sessions of a worker engine."""
    handler_map = dict(handlers)

    async def run(stop: asyncio.Event) -> None:
        await runner(settings, sessions, processed_model, handler_map, stop=stop)

    return Supervisor(
        f"{settings.service_name}-consumer",
        run,
        enabled=bool(settings.rabbitmq_url),
        **options,
    )


def relay_supervisor(
    settings: ServiceSettings,
    *,
    runner: RelayRunner = run_relay,
    **options: float,
) -> Supervisor:
    """Supervised outbox relay for the service's own database (one-connection engine)."""

    async def run(stop: asyncio.Event) -> None:
        await runner(settings, stop=stop)

    return Supervisor(
        f"{settings.service_name}-relay",
        run,
        enabled=bool(settings.rabbitmq_url and settings.database_url),
        **options,
    )


@contextlib.asynccontextmanager
async def background_lifespan(
    *components: BackgroundComponent, dispose: Iterable[AsyncEngine] = ()
) -> AsyncIterator[None]:
    """Start `components` in order; on exit stop them in reverse and dispose the engines."""
    started: list[BackgroundComponent] = []
    try:
        for component in components:
            component.start()
            started.append(component)
        yield
    finally:
        for component in reversed(started):
            try:
                await component.stop()
            except Exception as exc:  # noqa: BLE001 - shutdown continues with the rest
                logger.error("background_stop_failed", error=f"{type(exc).__name__}: {exc}")
        for engine in dispose:
            await engine.dispose()
