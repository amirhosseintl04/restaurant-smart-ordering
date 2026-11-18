"""Consumer runner: retry routing, envelope rejection, idempotency (F1-16, F1-17, SAD 6.3).

Runs on in-memory SQLite with fake messages and a fake confirming publisher.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import aio_pika
import pytest
from sqlalchemy import String, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.consumer import (
    ERROR_HEADER,
    EventConsumer,
    Outcome,
    failure_route,
    forwarded_message,
    retries_done,
)
from platform_lib.context import current_correlation_id, current_event_id, current_tenant_id
from platform_lib.db import session_factory
from platform_lib.envelope import EventEnvelope
from platform_lib.outbox import ProcessedEventMixin
from platform_lib.topology import RETRY_COUNT_HEADER

QUEUE = "notification.q"


class Base(DeclarativeBase):
    pass


class ProcessedEvent(ProcessedEventMixin, Base):
    pass


class Delivery(Base):
    __tablename__ = "deliveries"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    order_id: Mapped[str] = mapped_column(String(64))


class FakeMessage:
    def __init__(self, body: bytes, headers: dict[str, Any] | None = None) -> None:
        self.body = body
        self.headers = headers or {}
        self.message_id = "m-1"
        self.correlation_id = "c-7d1e3a90"
        self.content_type = "application/json"
        self.content_encoding = "utf-8"
        self.type = "OrderCreated"
        self.log: list[str] = []

    async def ack(self) -> None:
        self.log.append("ack")

    async def nack(self, requeue: bool = True) -> None:
        self.log.append(f"nack(requeue={requeue})")


class FakePublisher:
    def __init__(self, log: list[str] | None = None, fail: bool = False) -> None:
        self.sent: list[tuple[str, aio_pika.Message]] = []
        self.log = log
        self.fail = fail

    async def publish(self, routing_key: str, message: aio_pika.Message) -> None:
        if self.fail:
            raise ConnectionError("channel closed")
        self.sent.append((routing_key, message))
        if self.log is not None:
            self.log.append(f"publish {routing_key}")


def _event(**overrides: object) -> EventEnvelope:
    values: dict = {
        "event_type": "OrderCreated",
        "data": {"order_id": "ord_501"},
        "producer": "order-service",
        "tenant_id": "rest_42",
        "correlation_id": "c-7d1e3a90",
    }
    values.update(overrides)
    return EventEnvelope.new(**values)


def run[T](factory: Callable[[async_sessionmaker[AsyncSession]], Awaitable[T]]) -> T:
    async def main() -> T:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        try:
            return await factory(session_factory(engine))
        finally:
            await engine.dispose()

    return asyncio.run(main())


async def _deliveries(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as session:
        return await session.scalar(select(func.count()).select_from(Delivery)) or 0


async def record(session: AsyncSession, envelope: EventEnvelope) -> None:
    session.add(Delivery(tenant_id=envelope.tenant_id, order_id=envelope.data["order_id"]))


async def fail(session: AsyncSession, envelope: EventEnvelope) -> None:
    session.add(Delivery(tenant_id=envelope.tenant_id, order_id="partial"))
    raise ConnectionError("Bale API unavailable")


# Retry routing (pure) -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (None, 0),
        ({}, 0),
        ({RETRY_COUNT_HEADER: 2}, 2),
        ({RETRY_COUNT_HEADER: "1"}, 1),
        ({RETRY_COUNT_HEADER: b"3"}, 3),
        ({RETRY_COUNT_HEADER: "x"}, 0),
        ({RETRY_COUNT_HEADER: -4}, 0),
    ],
)
def test_retries_done_reads_the_header(headers: dict | None, expected: int) -> None:
    assert retries_done(headers) == expected


def test_failure_route_walks_three_delays_then_the_dlq() -> None:
    routes = [failure_route(QUEUE, {RETRY_COUNT_HEADER: n} if n else None) for n in range(5)]
    assert routes == [
        ("notification.q.retry.10s", 1),
        ("notification.q.retry.1m", 2),
        ("notification.q.retry.5m", 3),
        ("notification.q.dlq", 3),
        ("notification.q.dlq", 4),
    ]


def test_forwarded_message_keeps_ids_and_drops_broker_headers() -> None:
    original = FakeMessage(b"{}", {"tenant_id": "rest_42", "x-death": [{"count": 1}]})
    copy = forwarded_message(original, 2, "ValueError: " + "x" * 900)  # type: ignore[arg-type]
    assert copy.body == b"{}"
    assert copy.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert (copy.message_id, copy.correlation_id, copy.type) == (
        "m-1",
        "c-7d1e3a90",
        "OrderCreated",
    )
    assert copy.headers[RETRY_COUNT_HEADER] == 2
    assert copy.headers["tenant_id"] == "rest_42"
    assert "x-death" not in copy.headers
    assert len(copy.headers[ERROR_HEADER]) == 500


# Handling -------------------------------------------------------------------------------


def _consumer(
    sessions: async_sessionmaker[AsyncSession], publisher: FakePublisher, handler: Any = record
) -> EventConsumer:
    return EventConsumer(QUEUE, sessions, ProcessedEvent, {"OrderCreated": handler}, publisher)


def test_success_runs_the_handler_and_acks() -> None:
    seen: list[tuple] = []

    async def handler(session: AsyncSession, envelope: EventEnvelope) -> None:
        seen.append((current_correlation_id(), current_tenant_id(), current_event_id()))
        await record(session, envelope)

    event = _event()
    message = FakeMessage(event.to_bytes())
    publisher = FakePublisher()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> tuple:
        outcome = await _consumer(sessions, publisher, handler).handle(message)  # type: ignore[arg-type]
        return outcome, await _deliveries(sessions)

    assert run(scenario) == (Outcome.PROCESSED, 1)
    assert message.log == ["ack"]
    assert publisher.sent == []
    assert seen == [("c-7d1e3a90", "rest_42", str(event.event_id))]


def test_duplicate_delivery_has_one_effect() -> None:
    body = _event().to_bytes()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> tuple:
        consumer = _consumer(sessions, FakePublisher())
        first = await consumer.handle(FakeMessage(body))  # type: ignore[arg-type]
        second = await consumer.handle(FakeMessage(body))  # type: ignore[arg-type]
        return first, second, await _deliveries(sessions)

    assert run(scenario) == (Outcome.PROCESSED, Outcome.DUPLICATE, 1)


def test_handler_failure_republishes_to_the_next_retry_queue_before_acking() -> None:
    log: list[str] = []
    publisher = FakePublisher(log)
    message = FakeMessage(_event().to_bytes(), {RETRY_COUNT_HEADER: 1})
    message.log = log

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> tuple:
        outcome = await _consumer(sessions, publisher, fail).handle(message)  # type: ignore[arg-type]
        return outcome, await _deliveries(sessions)

    assert run(scenario) == (Outcome.RETRIED, 0)  # the partial change rolled back
    assert log == ["publish notification.q.retry.1m", "ack"]  # confirm first, then ack
    forwarded = publisher.sent[0][1]
    assert forwarded.headers[RETRY_COUNT_HEADER] == 2
    assert forwarded.headers[ERROR_HEADER] == "ConnectionError: Bale API unavailable"
    assert forwarded.body == message.body


def test_failure_after_the_third_retry_goes_to_the_dlq() -> None:
    publisher = FakePublisher()
    message = FakeMessage(_event().to_bytes(), {RETRY_COUNT_HEADER: 3})

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> Outcome:
        return await _consumer(sessions, publisher, fail).handle(message)  # type: ignore[arg-type]

    assert run(scenario) == Outcome.DEAD_LETTERED
    assert publisher.sent[0][0] == "notification.q.dlq"
    assert publisher.sent[0][1].headers[RETRY_COUNT_HEADER] == 3
    assert message.log == ["ack"]


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"\xff\xfe",
        json.dumps({"event_type": "OrderCreated"}).encode(),
        json.dumps({**_event().to_json(), "extra": 1}).encode(),
        json.dumps({**_event().to_json(), "occurred_at": "2026-11-18T10:00:00+03:30"}).encode(),
    ],
)
def test_invalid_envelope_goes_straight_to_the_dlq(body: bytes) -> None:
    log: list[str] = []
    publisher = FakePublisher(log)
    message = FakeMessage(body)
    message.log = log
    called: list[bool] = []

    async def handler(session: AsyncSession, envelope: EventEnvelope) -> None:
        called.append(True)

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> Outcome:
        return await _consumer(sessions, publisher, handler).handle(message)  # type: ignore[arg-type]

    assert run(scenario) == Outcome.DEAD_LETTERED
    assert log == ["publish notification.q.dlq", "ack"]
    assert publisher.sent[0][1].headers[ERROR_HEADER].startswith("invalid envelope:")
    assert called == []


def test_event_without_a_handler_is_acked_and_ignored() -> None:
    message = FakeMessage(_event(event_type="OrderUpdated").to_bytes())
    publisher = FakePublisher()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> Outcome:
        return await _consumer(sessions, publisher).handle(message)  # type: ignore[arg-type]

    assert run(scenario) == Outcome.IGNORED
    assert message.log == ["ack"]
    assert publisher.sent == []


def test_failed_republish_requeues_the_original_instead_of_acking() -> None:
    message = FakeMessage(_event().to_bytes())

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> object:
        consumer = _consumer(sessions, FakePublisher(fail=True), fail)
        with pytest.raises(ConnectionError):
            await consumer.handle(FakeMessage(message.body))  # type: ignore[arg-type]
        return await consumer.handle_safely(message)  # type: ignore[arg-type]

    assert run(scenario) is None
    assert message.log == ["nack(requeue=True)"]
