"""Outbox relay: publishes a service's `outbox` rows to RabbitMQ (I1-05; SAD 6.3, ADR-10).

One relay process runs beside each publishing service, against that service's own database:

    python -m platform_lib.relay        # reads SERVICE_NAME, DATABASE_URL, RABBITMQ_URL

Each poll opens one transaction, locks up to `OUTBOX_BATCH_SIZE` unpublished rows oldest
first with `FOR UPDATE SKIP LOCKED` (a second relay process skips them instead of publishing
them twice), publishes each envelope to `domain.events` with its routing key as a persistent
message, waits for the publisher confirm, and sets `published_at` in the same transaction.
When the batch was not full the relay sleeps `OUTBOX_POLL_INTERVAL` seconds.

Delivery is at least once: a crash or lost confirm between the broker's ack and the commit
leaves the row unpublished, so it is sent again later; consumers drop the duplicate through
`processed_events` (`platform_lib.outbox.process_once`). A failed publish stops the batch,
keeps the order of the remaining rows, records `attempts` and `last_error`, and is retried
after a doubling back-off (capped at 30 s); the robust connection reconnects after a broker
restart.
"""

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import aio_pika
from aio_pika.abc import AbstractExchange
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

from platform_lib.context import bound_context
from platform_lib.db import create_engine, session_factory
from platform_lib.envelope import utc_now
from platform_lib.lifecycle import install_shutdown_handlers, wait_or_stop
from platform_lib.logs import configure_logging, get_logger
from platform_lib.outbox import OutboxMixin
from platform_lib.settings import ServiceSettings, get_settings
from platform_lib.topology import (
    CONSUMER_QUEUES,
    connect,
    declare_consumer_topology,
    declare_exchange,
)

PUBLISH_TIMEOUT_SECONDS = 10.0
MAX_ERROR_LENGTH = 2000
MAX_BACKOFF_SECONDS = 30.0

logger = get_logger(__name__)


class _RelayBase(DeclarativeBase):
    pass


class RelayOutbox(OutboxMixin, _RelayBase):
    """The relay's own mapping of the service's `outbox` table (same columns, no service code)."""


class OutboxPublisher(Protocol):
    async def publish(self, row: OutboxMixin) -> None:
        """Send the row's envelope and return only after the broker confirmed it."""


def outbox_message(row: OutboxMixin) -> aio_pika.Message:
    """The AMQP message for an outbox row: the envelope as JSON, persistent, with IDs."""
    body = json.dumps(row.payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return aio_pika.Message(
        body=body,
        content_type="application/json",
        content_encoding="utf-8",
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=str(row.event_id),
        correlation_id=row.correlation_id,
        type=row.event_type,
        headers={"tenant_id": row.tenant_id, "event_version": row.event_version},
    )


class AmqpOutboxPublisher:
    """Publishes on a channel opened with publisher confirms and `on_return_raises=True`."""

    def __init__(
        self, exchange: AbstractExchange, timeout: float = PUBLISH_TIMEOUT_SECONDS
    ) -> None:
        self._exchange = exchange
        self._timeout = timeout

    async def publish(self, row: OutboxMixin) -> None:
        # mandatory=True: an unroutable message raises instead of being dropped silently.
        await self._exchange.publish(
            outbox_message(row), routing_key=row.routing_key, mandatory=True, timeout=self._timeout
        )


def backoff_seconds(poll_interval: float, failures: int) -> float:
    """Wait after `failures` consecutive failed polls: doubling, capped at 30 seconds."""
    return min(poll_interval * 2 ** max(failures - 1, 0), MAX_BACKOFF_SECONDS)


@dataclass(frozen=True)
class BatchResult:
    published: int
    failed: bool


class OutboxRelay:
    """Polling publisher for one service database."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        model: type[OutboxMixin],
        publisher: OutboxPublisher,
        *,
        batch_size: int = 100,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self._sessions = sessions
        self._model = model
        self._publisher = publisher
        self.batch_size = batch_size

    def pending_query(self) -> Select:
        """Unpublished rows oldest first, locked; rows locked by another relay are skipped."""
        model = self._model
        return (
            select(model)
            .where(model.published_at.is_(None))
            .order_by(model.created_at, model.occurred_at, model.event_id)
            .limit(self.batch_size)
            .with_for_update(skip_locked=True)
        )

    async def publish_batch(self) -> BatchResult:
        """Publish one batch in one transaction; rows are marked sent as they are confirmed."""
        published = 0
        failed = False
        async with self._sessions() as session, session.begin():
            rows: Sequence[OutboxMixin] = (await session.scalars(self.pending_query())).all()
            for row in rows:
                with bound_context(
                    correlation_id=row.correlation_id,
                    tenant_id=row.tenant_id,
                    event_id=str(row.event_id),
                ):
                    row.attempts = (row.attempts or 0) + 1
                    try:
                        await self._publisher.publish(row)
                    except Exception as exc:  # noqa: BLE001 - any broker error retries later
                        row.last_error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_LENGTH]
                        logger.warning(
                            "outbox_publish_failed",
                            event_type=row.event_type,
                            routing_key=row.routing_key,
                            attempts=row.attempts,
                            error=row.last_error,
                        )
                        failed = True
                        break  # keep the order: later rows wait for this one
                    row.published_at = utc_now()
                    row.last_error = None
                    published += 1
                    logger.info(
                        "outbox_event_published",
                        event_type=row.event_type,
                        routing_key=row.routing_key,
                    )
        return BatchResult(published, failed)

    async def run(self, stop: asyncio.Event, poll_interval: float = 1.0) -> None:
        """Poll until `stop` is set; the batch in progress is finished and committed first."""
        logger.info("outbox_relay_started", batch_size=self.batch_size, poll_interval=poll_interval)
        failures = 0
        while not stop.is_set():
            try:
                result = await self.publish_batch()
            except Exception as exc:  # noqa: BLE001 - e.g. database restart; retry later
                logger.warning("outbox_poll_failed", error=f"{type(exc).__name__}: {exc}")
                result = BatchResult(0, True)
            failures = failures + 1 if result.failed else 0
            if result.failed:
                await wait_or_stop(stop, backoff_seconds(poll_interval, failures))
            elif result.published < self.batch_size:
                await wait_or_stop(stop, poll_interval)
        logger.info("outbox_relay_stopped")


async def run_relay(
    settings: ServiceSettings,
    *,
    stop: asyncio.Event | None = None,
    model: type[OutboxMixin] = RelayOutbox,
    declare_consumer_queues: bool = True,
) -> None:
    """Connect to the service database and the broker and relay until `stop` is set.

    The consumer queues of SAD 7.3 are declared first (idempotent), so an event published
    before its consumer has ever started is queued rather than dropped as unroutable.
    """
    if not settings.rabbitmq_url:
        raise ValueError("RABBITMQ_URL is not set")
    stop = stop or asyncio.Event()
    # One transaction at a time: one connection is enough (pool budget, F1-10).
    engine = create_engine(settings, pool_size=1, max_overflow=0)
    connection = await connect(settings.rabbitmq_url)
    try:
        channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
        exchange = await declare_exchange(channel, settings.events_exchange)
        if declare_consumer_queues:
            for queue in CONSUMER_QUEUES:
                await declare_consumer_topology(channel, queue, settings.events_exchange)
        relay = OutboxRelay(
            session_factory(engine),
            model,
            AmqpOutboxPublisher(exchange),
            batch_size=settings.outbox_batch_size,
        )
        await relay.run(stop, settings.outbox_poll_interval)
    finally:
        await connection.close()
        await engine.dispose()


async def _main() -> None:
    settings = get_settings()
    configure_logging(settings.service_name, settings.log_level)
    stop = asyncio.Event()
    install_shutdown_handlers(stop)
    await run_relay(settings, stop=stop)


if __name__ == "__main__":
    asyncio.run(_main())
