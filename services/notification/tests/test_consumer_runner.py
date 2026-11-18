"""Notification handlers driven through the platform runner `EventConsumer` (F1-16, F1-17).

Fake AMQP messages and a fake confirming publisher record the order of publish and ack, so
the tests show that a failure is republished to the retry queue (or an invalid envelope to the
DLQ) before the original is acked, and that Notification never acks a failure itself.
"""

import asyncio
import json
from typing import Any

import aio_pika
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from notification_service.application.handlers import order_event_handlers
from notification_service.infrastructure.models import Delivery, ProcessedEvent
from platform_lib.consumer import EventConsumer, Outcome
from platform_lib.topology import RETRY_COUNT_HEADER

QUEUE = "notification.q"


class FakeMessage:
    def __init__(self, body: bytes, log: list[str]) -> None:
        self.body = body
        self.headers: dict[str, Any] = {}
        self.message_id = "m-1"
        self.correlation_id = "c-7d1e3a90"
        self.content_type = "application/json"
        self.content_encoding = "utf-8"
        self.type = "OrderCreated"
        self.log = log

    async def ack(self) -> None:
        self.log.append("ack")

    async def nack(self, requeue: bool = True) -> None:
        self.log.append(f"nack(requeue={requeue})")


class FakePublisher:
    def __init__(self, log: list[str]) -> None:
        self.sent: list[tuple[str, aio_pika.Message]] = []
        self.log = log

    async def publish(self, routing_key: str, message: aio_pika.Message) -> None:
        self.sent.append((routing_key, message))
        self.log.append(f"publish {routing_key}")


def _run(sessions: async_sessionmaker, body: bytes) -> tuple[Outcome, list[str], FakePublisher]:
    log: list[str] = []
    publisher = FakePublisher(log)
    consumer = EventConsumer(QUEUE, sessions, ProcessedEvent, order_event_handlers(), publisher)
    outcome = asyncio.run(consumer.handle(FakeMessage(body, log)))
    return outcome, log, publisher


def _count(sessions: async_sessionmaker, model: type) -> int:
    async def count() -> int:
        async with sessions() as session:
            return await session.scalar(select(func.count()).select_from(model))

    return asyncio.run(count())


def test_valid_event_is_processed_then_acked(sessions, logs, example) -> None:
    outcome, log, publisher = _run(sessions, json.dumps(example("OrderCreated")).encode())
    assert outcome is Outcome.PROCESSED
    assert log == ["ack"]
    assert publisher.sent == []
    assert _count(sessions, Delivery) == 1
    assert len(logs.lines("would_notify")) == 1


def test_redelivered_event_is_acked_without_second_effect(sessions, logs, example) -> None:
    body = json.dumps(example("OrderCreated")).encode()
    assert _run(sessions, body)[0] is Outcome.PROCESSED
    outcome, log, _ = _run(sessions, body)
    assert outcome is Outcome.DUPLICATE
    assert log == ["ack"]
    assert _count(sessions, Delivery) == 1
    assert len(logs.lines("would_notify")) == 1


def test_invalid_envelope_goes_to_dlq_before_ack(sessions, logs, example) -> None:
    raw = example("OrderCreated")
    del raw["tenant_id"]
    outcome, log, publisher = _run(sessions, json.dumps(raw).encode())
    assert outcome is Outcome.DEAD_LETTERED
    assert log == [f"publish {QUEUE}.dlq", "ack"]
    assert _count(sessions, Delivery) == 0
    assert _count(sessions, ProcessedEvent) == 0
    assert logs.lines("would_notify") == []


def test_invalid_payload_is_retried_before_ack(sessions, logs, example) -> None:
    raw = example("OrderCancelled")
    raw["data"]["cancelled_by"] = "system"
    outcome, log, publisher = _run(sessions, json.dumps(raw).encode())

    assert outcome is Outcome.RETRIED
    assert log == [f"publish {QUEUE}.retry.10s", "ack"]
    [(_, message)] = publisher.sent
    assert message.headers[RETRY_COUNT_HEADER] == 1
    assert "InvalidOrderEventError" in message.headers["x-last-error"]
    assert _count(sessions, Delivery) == 0
    assert _count(sessions, ProcessedEvent) == 0
    assert logs.lines("would_notify") == []
    [failure] = logs.lines("event_handler_failed")
    assert failure["correlation_id"] == raw["correlation_id"]


def test_event_type_without_handler_is_ignored(sessions, example) -> None:
    raw = example("OrderCreated")
    raw["event_type"] = "OrderArchived"
    outcome, log, _ = _run(sessions, json.dumps(raw).encode())
    assert outcome is Outcome.IGNORED
    assert log == ["ack"]
    assert _count(sessions, Delivery) == 0
