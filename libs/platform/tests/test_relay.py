"""Outbox relay: row selection, ordering, marking and failure handling (I1-05, SAD 6.3).

Runs on in-memory SQLite with a fake publisher; the PostgreSQL locking clause is checked on
the compiled SQL. The real broker and database are exercised in `test_broker_integration.py`.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import aio_pika
import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from platform_lib.context import current_correlation_id, current_event_id, current_tenant_id
from platform_lib.db import session_factory
from platform_lib.envelope import EventEnvelope
from platform_lib.outbox import OutboxMixin, add_to_outbox
from platform_lib.relay import OutboxRelay, RelayOutbox, backoff_seconds, outbox_message
from platform_lib.settings import ServiceSettings


class FakePublisher:
    def __init__(self, fail_on: set[int] | None = None) -> None:
        self.sent: list[tuple[str, str]] = []
        self.contexts: list[tuple] = []
        self.fail_on = fail_on or set()
        self.calls = 0

    async def publish(self, row: OutboxMixin) -> None:
        self.calls += 1
        if self.calls in self.fail_on:
            raise ConnectionError("broker unreachable")
        self.contexts.append((current_correlation_id(), current_tenant_id(), current_event_id()))
        self.sent.append((str(row.event_id), row.routing_key))


def _event(n: int, **overrides: object) -> EventEnvelope:
    values: dict = {
        "event_type": "OrderCreated",
        "data": {"order_id": f"ord_{n}"},
        "producer": "order-service",
        "tenant_id": "rest_42",
        "correlation_id": f"c-{n}",
    }
    values.update(overrides)
    return EventEnvelope.new(**values)


def run[T](factory: Callable[[async_sessionmaker[AsyncSession]], Awaitable[T]]) -> T:
    async def main() -> T:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as connection:
            await connection.run_sync(RelayOutbox.metadata.create_all)
        try:
            return await factory(session_factory(engine))
        finally:
            await engine.dispose()

    return asyncio.run(main())


async def _stage(sessions: async_sessionmaker[AsyncSession], events: list[EventEnvelope]) -> None:
    base = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)
    async with sessions() as session, session.begin():
        for index, event in enumerate(events):
            row = add_to_outbox(session, RelayOutbox, event)
            row.created_at = base + timedelta(seconds=index)


async def _rows(sessions: async_sessionmaker[AsyncSession]) -> list[RelayOutbox]:
    async with sessions() as session:
        return list((await session.scalars(select(RelayOutbox))).all())


def test_pending_query_locks_with_skip_locked_on_postgresql() -> None:
    relay = OutboxRelay(None, RelayOutbox, FakePublisher(), batch_size=7)  # type: ignore[arg-type]
    sql = str(relay.pending_query().compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE SKIP LOCKED" in sql
    assert "published_at IS NULL" in sql
    assert "ORDER BY outbox.created_at, outbox.occurred_at, outbox.event_id" in sql
    assert "LIMIT" in sql


def test_publishes_unsent_rows_in_order_and_marks_them_sent() -> None:
    events = [_event(n) for n in range(3)]
    publisher = FakePublisher()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> tuple:
        await _stage(sessions, events)
        result = await OutboxRelay(sessions, RelayOutbox, publisher).publish_batch()
        again = await OutboxRelay(sessions, RelayOutbox, publisher).publish_batch()
        return result, again, await _rows(sessions)

    result, again, rows = run(scenario)
    assert (result.published, result.failed) == (3, False)
    assert (again.published, again.failed) == (0, False)  # nothing is sent twice
    assert publisher.sent == [(str(e.event_id), "order.created") for e in events]
    assert all(r.published_at is not None and r.attempts == 1 for r in rows)
    # Each publish runs with the row's IDs bound to the log context.
    assert publisher.contexts[0] == ("c-0", "rest_42", str(events[0].event_id))


def test_already_published_rows_are_skipped() -> None:
    events = [_event(n) for n in range(2)]
    publisher = FakePublisher()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> None:
        await _stage(sessions, events)
        async with sessions() as session, session.begin():
            row = await session.get(RelayOutbox, events[0].event_id)
            row.published_at = datetime.now(UTC)
        await OutboxRelay(sessions, RelayOutbox, publisher).publish_batch()

    run(scenario)
    assert [s[0] for s in publisher.sent] == [str(events[1].event_id)]


def test_batch_size_limits_one_transaction() -> None:
    events = [_event(n) for n in range(5)]
    publisher = FakePublisher()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> list[int]:
        await _stage(sessions, events)
        relay = OutboxRelay(sessions, RelayOutbox, publisher, batch_size=2)
        return [(await relay.publish_batch()).published for _ in range(4)]

    assert run(scenario) == [2, 2, 1, 0]
    assert [s[0] for s in publisher.sent] == [str(e.event_id) for e in events]


def test_failed_publish_stops_the_batch_and_records_the_error() -> None:
    events = [_event(n) for n in range(3)]
    publisher = FakePublisher(fail_on={2})

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> tuple:
        await _stage(sessions, events)
        relay = OutboxRelay(sessions, RelayOutbox, publisher)
        first = await relay.publish_batch()
        after_failure = {r.event_id: r for r in await _rows(sessions)}
        second = await relay.publish_batch()
        return first, after_failure, second, {r.event_id: r for r in await _rows(sessions)}

    first, after_failure, second, final = run(scenario)
    assert (first.published, first.failed) == (1, True)
    failed_row = after_failure[events[1].event_id]
    assert failed_row.published_at is None
    assert failed_row.attempts == 1
    assert failed_row.last_error == "ConnectionError: broker unreachable"
    assert after_failure[events[2].event_id].attempts == 0  # not tried: order is kept
    assert (second.published, second.failed) == (2, False)
    assert [s[0] for s in publisher.sent] == [str(e.event_id) for e in events]
    assert final[events[1].event_id].attempts == 2
    assert final[events[1].event_id].last_error is None


def test_run_stops_when_the_stop_event_is_set() -> None:
    publisher = FakePublisher()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> list[RelayOutbox]:
        await _stage(sessions, [_event(1)])
        stop = asyncio.Event()
        task = asyncio.create_task(
            OutboxRelay(sessions, RelayOutbox, publisher).run(stop, poll_interval=0.01)
        )
        for _ in range(100):
            if publisher.sent:
                break
            await asyncio.sleep(0.01)
        stop.set()
        await asyncio.wait_for(task, timeout=2)
        return await _rows(sessions)

    rows = run(scenario)
    assert rows[0].published_at is not None
    assert len(publisher.sent) == 1


def test_run_survives_a_database_error() -> None:
    publisher = FakePublisher()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> int:
        relay = OutboxRelay(sessions, RelayOutbox, publisher)
        calls = 0
        stop = asyncio.Event()

        async def flaky() -> object:
            nonlocal calls
            calls += 1
            if calls == 3:
                stop.set()
            raise OSError("database restarting")

        relay.publish_batch = flaky  # type: ignore[method-assign]
        await asyncio.wait_for(relay.run(stop, poll_interval=0.01), timeout=2)
        return calls

    assert run(scenario) == 3


def test_batch_size_must_be_positive() -> None:
    with pytest.raises(ValueError):
        OutboxRelay(None, RelayOutbox, FakePublisher(), batch_size=0)  # type: ignore[arg-type]


def test_outbox_message_is_persistent_json_with_ids() -> None:
    event = _event(9, data={"order_id": "ord_9", "note": "بدون پیاز"})
    row = RelayOutbox(
        event_id=event.event_id,
        event_type=event.event_type,
        event_version=1,
        routing_key="order.created",
        tenant_id=event.tenant_id,
        correlation_id=event.correlation_id,
        payload=event.to_json(),
        occurred_at=event.occurred_at,
    )
    message = outbox_message(row)
    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert message.content_type == "application/json"
    assert message.message_id == str(event.event_id)
    assert message.correlation_id == "c-9"
    assert message.type == "OrderCreated"
    assert message.headers["tenant_id"] == "rest_42"
    assert json.loads(message.body) == event.to_json()
    assert EventEnvelope.model_validate_json(message.body) == event


def test_settings_defaults_for_relay_and_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OUTBOX_POLL_INTERVAL", "OUTBOX_BATCH_SIZE", "CONSUMER_PREFETCH"):
        monkeypatch.delenv(name, raising=False)
    settings = ServiceSettings(service_name="order-service")
    assert (settings.outbox_poll_interval, settings.outbox_batch_size) == (1.0, 100)
    assert settings.consumer_prefetch == 10
    monkeypatch.setenv("OUTBOX_POLL_INTERVAL", "0.5")
    monkeypatch.setenv("OUTBOX_BATCH_SIZE", "20")
    monkeypatch.setenv("CONSUMER_PREFETCH", "4")
    settings = ServiceSettings(service_name="order-service")
    assert (settings.outbox_poll_interval, settings.outbox_batch_size) == (0.5, 20)
    assert settings.consumer_prefetch == 4


def test_backoff_doubles_after_consecutive_failures_and_is_capped() -> None:
    assert [backoff_seconds(1.0, n) for n in (1, 2, 3, 4)] == [1.0, 2.0, 4.0, 8.0]
    assert backoff_seconds(1.0, 50) == 30.0
