"""Consumer runner with retries and DLQ (F1-16, F1-17; SAD 6.3, 7.3, 10.4).

A consuming service hands its handlers to `run_consumer`; the runner consumes the service's
queue (`<service>.q`, `topology.queue_for`) one message at a time:

    await run_consumer(
        settings, sessions, ProcessedEvent,
        handlers={"OrderCreated": on_order_created, "OrderCancelled": on_order_cancelled},
    )

Per message:

1. The envelope is validated (SAD 7.1). An invalid envelope is published to `<q>.dlq` with
   publisher confirms and then acked; retrying cannot fix it.
2. The handler for `event_type` runs inside `process_once`: the business change and the
   `processed_events` row commit in one transaction, so a duplicate delivery has no second
   effect. An event type without a handler is acked and logged (the queue's binding keys are
   wider than what a service needs, e.g. `order.*`).
3. Success: ack. Failure: the same message is republished, with confirms, to the next queue of
   `retry_target` (`.retry.10s`, `.retry.1m`, `.retry.5m`, then `.dlq`) with `x-retry-count`
   incremented, and only then is the original acked (F1-17: ack first could lose it). When
   the republish itself fails, the original is requeued with a nack instead.

`correlation_id`, `tenant_id` and `event_id` are bound to every log line of the message.
"""

import asyncio
import contextlib
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Protocol

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractIncomingMessage
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from platform_lib.context import bound_context
from platform_lib.envelope import parse_envelope
from platform_lib.lifecycle import install_shutdown_handlers
from platform_lib.logs import get_logger
from platform_lib.outbox import EventHandler, ProcessedEventMixin, process_once
from platform_lib.settings import ServiceSettings
from platform_lib.topology import (
    RETRY_COUNT_HEADER,
    ConsumerQueue,
    connect,
    declare_consumer_topology,
    dlq_name,
    queue_for,
    retry_target,
)

PUBLISH_TIMEOUT_SECONDS = 10.0
SHUTDOWN_GRACE_SECONDS = 30.0
ERROR_HEADER = "x-last-error"
MAX_ERROR_LENGTH = 500
# Broker-written dead-letter bookkeeping; not copied onto a republished message.
_BROKER_HEADERS = ("x-death", "x-first-death-", "x-last-death-")

logger = get_logger(__name__)


class Outcome(StrEnum):
    PROCESSED = "processed"
    DUPLICATE = "duplicate"
    IGNORED = "ignored"
    RETRIED = "retried"
    DEAD_LETTERED = "dead_lettered"


def retries_done(headers: Mapping[str, Any] | None) -> int:
    """Delayed retries a message has already had, from `x-retry-count` (missing or bad: 0)."""
    value = (headers or {}).get(RETRY_COUNT_HEADER, 0)
    if isinstance(value, bytes):
        value = value.decode("ascii", "replace")
    try:
        count = int(value)
    except (TypeError, ValueError):
        return 0
    return max(count, 0)


def failure_route(queue: str, headers: Mapping[str, Any] | None) -> tuple[str, int]:
    """Where a failed message goes next and the `x-retry-count` it carries there.

    A retry queue gets the count incremented; the DLQ keeps the retries actually done.
    """
    done = retries_done(headers)
    target = retry_target(queue, done)
    return target, done if target == dlq_name(queue) else done + 1


class RetryPublisher(Protocol):
    async def publish(self, routing_key: str, message: aio_pika.Message) -> None:
        """Send to the default exchange (queue name as routing key) and await the confirm."""


class AmqpRetryPublisher:
    """Publishes on a channel opened with publisher confirms and `on_return_raises=True`."""

    def __init__(self, channel: AbstractChannel, timeout: float = PUBLISH_TIMEOUT_SECONDS) -> None:
        self._channel = channel
        self._timeout = timeout

    async def publish(self, routing_key: str, message: aio_pika.Message) -> None:
        await self._channel.default_exchange.publish(
            message, routing_key=routing_key, mandatory=True, timeout=self._timeout
        )


def forwarded_message(
    message: AbstractIncomingMessage, retry_count: int, error: str
) -> aio_pika.Message:
    """A persistent copy of `message` with the new retry count and the last error."""
    headers = {
        key: value
        for key, value in (message.headers or {}).items()
        if not key.startswith(_BROKER_HEADERS)
    }
    headers[RETRY_COUNT_HEADER] = retry_count
    headers[ERROR_HEADER] = error[:MAX_ERROR_LENGTH]
    return aio_pika.Message(
        body=message.body,
        headers=headers,
        content_type=message.content_type or "application/json",
        content_encoding=message.content_encoding,
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=message.message_id,
        correlation_id=message.correlation_id,
        type=message.type,
    )


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


class EventConsumer:
    """Handles one delivery: validate, run the handler once, ack, retry or dead-letter."""

    def __init__(
        self,
        queue: str,
        sessions: async_sessionmaker[AsyncSession],
        processed_model: type[ProcessedEventMixin],
        handlers: Mapping[str, EventHandler],
        publisher: RetryPublisher,
    ) -> None:
        self.queue = queue
        self._sessions = sessions
        self._model = processed_model
        self._handlers = dict(handlers)
        self._publisher = publisher

    async def handle(self, message: AbstractIncomingMessage) -> Outcome:
        """Process the delivery; raises only when a retry or DLQ republish failed."""
        try:
            envelope = parse_envelope(message.body)
        except ValueError as exc:  # pydantic.ValidationError and bad UTF-8 are ValueErrors
            headers = message.headers or {}
            tenant = headers.get("tenant_id")
            with bound_context(
                correlation_id=message.correlation_id,
                tenant_id=tenant if isinstance(tenant, str) else None,
                event_id=message.message_id,
            ):
                error = "invalid envelope: " + _error_text(exc)
                target = dlq_name(self.queue)
                await self._publisher.publish(
                    target, forwarded_message(message, retries_done(headers), error)
                )
                await message.ack()
                logger.error(
                    "event_rejected", reason="invalid_envelope", target=target, error=error
                )
            return Outcome.DEAD_LETTERED

        with bound_context(
            correlation_id=envelope.correlation_id,
            tenant_id=envelope.tenant_id,
            event_id=str(envelope.event_id),
        ):
            handler = self._handlers.get(envelope.event_type)
            if handler is None:
                await message.ack()
                logger.info("event_ignored", event_type=envelope.event_type)
                return Outcome.IGNORED
            try:
                ran = await process_once(self._sessions, self._model, envelope, handler)
            except Exception as exc:  # noqa: BLE001 - any handler failure is retried
                target, count = failure_route(self.queue, message.headers)
                error = _error_text(exc)
                await self._publisher.publish(target, forwarded_message(message, count, error))
                await message.ack()
                dead = target == dlq_name(self.queue)
                log = logger.error if dead else logger.warning
                log(
                    "event_handler_failed",
                    event_type=envelope.event_type,
                    target=target,
                    retry_count=count,
                    error=error,
                )
                return Outcome.DEAD_LETTERED if dead else Outcome.RETRIED
            await message.ack()
            return Outcome.PROCESSED if ran else Outcome.DUPLICATE

    async def handle_safely(self, message: AbstractIncomingMessage) -> Outcome | None:
        """`handle`, but a failed republish requeues the original instead of raising."""
        try:
            return await self.handle(message)
        except Exception as exc:  # noqa: BLE001 - the broker redelivers the original
            with bound_context(correlation_id=message.correlation_id, event_id=message.message_id):
                logger.error("event_republish_failed", error=_error_text(exc))
                with contextlib.suppress(Exception):
                    await message.nack(requeue=True)
            return None


async def run_consumer(
    settings: ServiceSettings,
    sessions: async_sessionmaker[AsyncSession],
    processed_model: type[ProcessedEventMixin],
    handlers: Mapping[str, EventHandler],
    *,
    stop: asyncio.Event | None = None,
    queue: ConsumerQueue | None = None,
    declare_topology: bool = True,
    install_signal_handlers: bool = False,
) -> None:
    """Consume the service's queue until `stop` is set (or SIGTERM, when asked to install it).

    Messages are handled one at a time; at most `CONSUMER_PREFETCH` are delivered unacked.
    On shutdown the consumer is cancelled, the message in progress finishes (up to 30 s), and
    the connection closes, which returns any other unacked message to the queue.
    """
    if not settings.rabbitmq_url:
        raise ValueError("RABBITMQ_URL is not set")
    stop = stop or asyncio.Event()
    if install_signal_handlers:
        install_shutdown_handlers(stop)
    queue = queue or queue_for(settings.service_name)
    connection = await connect(settings.rabbitmq_url)
    try:
        channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
        await channel.set_qos(prefetch_count=settings.consumer_prefetch)
        if declare_topology:
            await declare_consumer_topology(channel, queue, settings.events_exchange)
        amqp_queue = await channel.declare_queue(queue.name, passive=True)
        consumer = EventConsumer(
            queue.name, sessions, processed_model, handlers, AmqpRetryPublisher(channel)
        )
        lock = asyncio.Lock()
        in_flight: set[asyncio.Future] = set()

        async def on_message(message: AbstractIncomingMessage) -> None:
            task = asyncio.current_task()
            if task is not None:
                in_flight.add(task)
            try:
                async with lock:
                    if stop.is_set():
                        await message.nack(requeue=True)
                        return
                    await consumer.handle_safely(message)
            finally:
                if task is not None:
                    in_flight.discard(task)

        tag = await amqp_queue.consume(on_message, no_ack=False)
        logger.info("consumer_started", queue=queue.name, prefetch=settings.consumer_prefetch)
        await stop.wait()
        await amqp_queue.cancel(tag)
        if in_flight:
            await asyncio.wait(set(in_flight), timeout=SHUTDOWN_GRACE_SECONDS)
        logger.info("consumer_stopped", queue=queue.name)
    finally:
        await connection.close()
