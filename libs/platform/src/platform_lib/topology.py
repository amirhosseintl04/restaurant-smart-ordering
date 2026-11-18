"""RabbitMQ topology of SAD 7.3, mirroring `contracts/events/registry.json`.

The names live in code, not read from `contracts/` at run time, because service images do not
ship the contracts folder; `tests/test_topology.py` keeps them equal to the registry.

Per consumer queue `<q>` (all durable, on the default exchange unless stated):

- `<q>` bound to the topic exchange `domain.events` with the consumer's binding keys; a
  rejected message (`nack`, no requeue) dead-letters to `<q>.dlq`.
- `<q>.retry.10s`, `<q>.retry.1m`, `<q>.retry.5m` with `x-message-ttl`; an expired message
  dead-letters back to `<q>` through the default exchange.
- `<q>.dlq` for inspection (alert on the first message, SAD 13.2).

A consumer that fails on a message republishes it to `retry_target(queue, retries_done)`
and acks the original: the first three failures go to the three delay queues in order, the
fourth goes to the DLQ (`MAX_RETRY_ATTEMPTS` delayed attempts after the first delivery).
Publishing belongs to the outbox relay (`platform_lib.relay`) and the consumer runner
(`platform_lib.consumer`).

The client is aio-pika: asyncio-native like FastAPI, maintained, supports publisher confirms
(needed by the relay, ADR-10) and robust reconnecting connections.
"""

import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractExchange, AbstractRobustConnection
from aio_pika.connection import make_url

from platform_lib.settings import DEFAULT_EVENTS_EXCHANGE

EXCHANGE_TYPE = "topic"
DLQ_SUFFIX = ".dlq"
MAX_RETRY_ATTEMPTS = 3
RETRY_COUNT_HEADER = "x-retry-count"


@dataclass(frozen=True)
class RetryDelay:
    suffix: str
    ttl_ms: int


RETRY_DELAYS: tuple[RetryDelay, ...] = (
    RetryDelay(".retry.10s", 10_000),
    RetryDelay(".retry.1m", 60_000),
    RetryDelay(".retry.5m", 300_000),
)


@dataclass(frozen=True)
class ConsumerQueue:
    name: str
    consumer: str
    bindings: tuple[str, ...]


# SAD 7.3 "Queues (one per consumer)".
CONSUMER_QUEUES: tuple[ConsumerQueue, ...] = (
    ConsumerQueue("notification.q", "notification-service", ("order.*",)),
    ConsumerQueue("analytics.q", "analytics-service", ("order.*", "suggestion.*", "customer.*")),
    ConsumerQueue("conversation.q", "conversation-service", ("catalog.*",)),
    ConsumerQueue("catalog.q", "catalog-service", ("restaurant.*",)),
    ConsumerQueue("order.q", "order-service", ("restaurant.*",)),
)

# SAD 7.2 / 7.3: routing key `<aggregate>.<event>` per event type.
ROUTING_KEYS: dict[str, str] = {
    "RestaurantRegistered": "restaurant.registered",
    "RestaurantSuspended": "restaurant.suspended",
    "CustomerRegistered": "customer.registered",
    "MenuItemUpdated": "catalog.menu_item_updated",
    "MenuItemAvailabilityChanged": "catalog.menu_item_availability_changed",
    "PromotionActivated": "catalog.promotion_activated",
    "PromotionExpired": "catalog.promotion_expired",
    "OrderCreated": "order.created",
    "OrderUpdated": "order.updated",
    "OrderStatusChanged": "order.status_changed",
    "OrderCancelled": "order.cancelled",
    "SuggestionShown": "suggestion.shown",
    "SuggestionAccepted": "suggestion.accepted",
    "SuggestionDeclined": "suggestion.declined",
}


def routing_key_for(event_type: str) -> str:
    try:
        return ROUTING_KEYS[event_type]
    except KeyError:
        raise KeyError(f"{event_type} is not in the event catalog (SAD 7.2)") from None


def queue_for(service_name: str) -> ConsumerQueue:
    for queue in CONSUMER_QUEUES:
        if queue.consumer == service_name:
            return queue
    raise KeyError(f"{service_name} consumes no events (SAD 7.3)")


def dlq_name(queue: str) -> str:
    return queue + DLQ_SUFFIX


def retry_queue_names(queue: str) -> list[str]:
    return [queue + delay.suffix for delay in RETRY_DELAYS]


def retry_target(queue: str, retries_done: int) -> str:
    """Queue that receives a message after a failed attempt, given the retries already done."""
    if retries_done < 0:
        raise ValueError("retries_done must be >= 0")
    if retries_done >= MAX_RETRY_ATTEMPTS:
        return dlq_name(queue)
    return queue + RETRY_DELAYS[retries_done].suffix


@dataclass(frozen=True)
class QueueDeclaration:
    name: str
    arguments: dict[str, Any]
    bindings: tuple[str, ...] = ()


def queue_plan(
    queue: ConsumerQueue, delays: tuple[RetryDelay, ...] = RETRY_DELAYS
) -> list[QueueDeclaration]:
    """Every queue a consumer needs, with arguments and exchange bindings (pure data).

    `delays` exists only so integration tests can declare a throw-away queue with short TTLs;
    the suffixes must stay those of `RETRY_DELAYS`, because `retry_target` routes by suffix.
    """
    if [d.suffix for d in delays] != [d.suffix for d in RETRY_DELAYS]:
        raise ValueError("retry delay suffixes must match RETRY_DELAYS")
    plan = [
        QueueDeclaration(
            queue.name,
            {"x-dead-letter-exchange": "", "x-dead-letter-routing-key": dlq_name(queue.name)},
            queue.bindings,
        )
    ]
    for delay in delays:
        plan.append(
            QueueDeclaration(
                queue.name + delay.suffix,
                {
                    "x-message-ttl": delay.ttl_ms,
                    "x-dead-letter-exchange": "",
                    "x-dead-letter-routing-key": queue.name,
                },
            )
        )
    plan.append(QueueDeclaration(dlq_name(queue.name), {}))
    return plan


async def declare_exchange(
    channel: AbstractChannel, name: str = DEFAULT_EVENTS_EXCHANGE
) -> AbstractExchange:
    """The durable topic exchange; publishers (relay) and consumers both declare it."""
    return await channel.declare_exchange(name, aio_pika.ExchangeType.TOPIC, durable=True)


async def declare_consumer_topology(
    channel: AbstractChannel,
    queue: ConsumerQueue,
    exchange_name: str = DEFAULT_EVENTS_EXCHANGE,
    delays: tuple[RetryDelay, ...] = RETRY_DELAYS,
) -> None:
    """Declare the exchange, the consumer queue with its bindings, retry queues and DLQ.

    Idempotent: declaring an existing queue with the same arguments is a no-op in RabbitMQ.
    """
    exchange = await declare_exchange(channel, exchange_name)
    for declaration in queue_plan(queue, delays):
        declared = await channel.declare_queue(
            declaration.name, durable=True, arguments=declaration.arguments
        )
        for binding in declaration.bindings:
            await declared.bind(exchange, routing_key=binding)


async def connect(url: str) -> AbstractRobustConnection:
    """A reconnecting connection to RABBITMQ_URL.

    Same as `aio_pika.connect_robust`, but a failed or cancelled first attempt closes the
    connection object: otherwise its internal reconnect task keeps running, swallows
    cancellation and blocks the event loop's shutdown (F1-29).
    """
    connection = aio_pika.RobustConnection(make_url(url))
    try:
        await connection.connect()
    except BaseException:
        with contextlib.suppress(Exception):
            await connection.close()
        raise
    return connection


def broker_check(
    get_connection: Callable[[], AbstractRobustConnection | None],
) -> Callable[[], Awaitable[bool]]:
    """Readiness check: the service's long-lived connection exists and is open."""

    async def check() -> bool:
        connection = get_connection()
        return connection is not None and not connection.is_closed

    return check
