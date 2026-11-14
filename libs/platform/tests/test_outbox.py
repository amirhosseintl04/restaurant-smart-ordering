"""Outbox and processed_events mixins and the idempotent-consumer helper (SAD 6.3, ADR-10).

Runs on in-memory SQLite (aiosqlite); the helper uses only portable SQL.
"""

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy import String, func, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.context import current_event_id
from platform_lib.db import async_database_url, create_engine, session_factory
from platform_lib.envelope import EventEnvelope
from platform_lib.outbox import OutboxMixin, ProcessedEventMixin, add_to_outbox, process_once
from platform_lib.settings import ServiceSettings


class Base(DeclarativeBase):
    pass


class Outbox(OutboxMixin, Base):
    pass


class ProcessedEvent(ProcessedEventMixin, Base):
    pass


class Delivery(Base):
    """Stand-in for a consumer's business table."""

    __tablename__ = "deliveries"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    order_id: Mapped[str] = mapped_column(String(64))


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


async def _count(sessions: async_sessionmaker[AsyncSession], model: type) -> int:
    async with sessions() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


def _record_delivery(seen: list[str | None]) -> Callable[..., Awaitable[None]]:
    async def handler(session: AsyncSession, envelope: EventEnvelope) -> None:
        seen.append(current_event_id())
        session.add(Delivery(tenant_id=envelope.tenant_id, order_id=envelope.data["order_id"]))

    return handler


def test_tables_have_the_expected_names_and_tenant_columns() -> None:
    assert Outbox.__table__.name == "outbox"
    assert ProcessedEvent.__table__.name == "processed_events"
    for table in (Outbox.__table__, ProcessedEvent.__table__):
        assert "tenant_id" in table.columns
        assert [c.name for c in table.primary_key.columns] == ["event_id"]
    assert {i.name for i in Outbox.__table__.indexes} >= {"ix_outbox_unpublished"}


def test_add_to_outbox_stores_the_envelope_in_the_callers_transaction() -> None:
    event = _event()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> Outbox:
        async with sessions() as session, session.begin():
            add_to_outbox(session, Outbox, event)
        async with sessions() as session:
            return (await session.scalars(select(Outbox))).one()

    row = run(scenario)
    assert row.event_id == event.event_id
    assert row.routing_key == "order.created"
    assert row.tenant_id == "rest_42"
    assert row.payload == event.to_json()
    assert row.published_at is None
    assert row.attempts == 0


def test_rolled_back_business_change_leaves_no_outbox_row() -> None:
    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> int:
        with pytest.raises(RuntimeError):
            async with sessions() as session, session.begin():
                add_to_outbox(session, Outbox, _event())
                raise RuntimeError("business rule failed")
        return await _count(sessions, Outbox)

    assert run(scenario) == 0


def test_event_is_processed_once() -> None:
    event = _event()
    seen: list[str | None] = []

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> tuple:
        first = await process_once(sessions, ProcessedEvent, event, _record_delivery(seen))
        second = await process_once(sessions, ProcessedEvent, event, _record_delivery(seen))
        return (
            first,
            second,
            await _count(sessions, Delivery),
            await _count(sessions, ProcessedEvent),
        )

    assert run(scenario) == (True, False, 1, 1)
    assert seen == [str(event.event_id)]  # event_id bound to the log context in the handler


def test_handler_failure_rolls_back_the_marker_so_the_event_can_be_retried() -> None:
    event = _event()

    async def failing(session: AsyncSession, envelope: EventEnvelope) -> None:
        session.add(Delivery(tenant_id=envelope.tenant_id, order_id="ord_501"))
        raise ConnectionError("downstream failed")

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> tuple:
        with pytest.raises(ConnectionError):
            await process_once(sessions, ProcessedEvent, event, failing)
        after_failure = (await _count(sessions, ProcessedEvent), await _count(sessions, Delivery))
        retried = await process_once(sessions, ProcessedEvent, event, _record_delivery([]))
        return after_failure, retried, await _count(sessions, Delivery)

    assert run(scenario) == ((0, 0), True, 1)


def test_different_events_are_both_processed() -> None:
    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> int:
        for _ in range(2):
            assert await process_once(sessions, ProcessedEvent, _event(), _record_delivery([]))
        return await _count(sessions, Delivery)

    assert run(scenario) == 2


def test_marker_insert_conflict_counts_as_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    """A concurrent delivery that passed the existence check loses on the primary key."""
    event = _event()

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> tuple:
        assert await process_once(sessions, ProcessedEvent, event, _record_delivery([]))
        original_scalar = AsyncSession.scalar

        async def blind_scalar(self: AsyncSession, *args: object, **kwargs: object) -> object:
            return None  # simulate the race: the row is not visible yet

        monkeypatch.setattr(AsyncSession, "scalar", blind_scalar)
        try:
            duplicate = await process_once(sessions, ProcessedEvent, event, _record_delivery([]))
        finally:
            monkeypatch.setattr(AsyncSession, "scalar", original_scalar)
        return duplicate, await _count(sessions, Delivery)

    assert run(scenario) == (False, 1)


def test_tables_are_created_with_portable_types() -> None:
    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> set[str]:
        async with sessions() as session:
            connection = await session.connection()
            return set(await connection.run_sync(lambda c: inspect(c).get_table_names()))

    assert {"outbox", "processed_events"} <= run(scenario)


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (
            "postgresql://u:p@postgres:5432/order_db",
            "postgresql+asyncpg://u:p@postgres:5432/order_db",
        ),
        ("postgres://u:p@postgres/order_db", "postgresql+asyncpg://u:p@postgres/order_db"),
        ("postgresql+asyncpg://u:p@h/db", "postgresql+asyncpg://u:p@h/db"),
        ("sqlite+aiosqlite:///:memory:", "sqlite+aiosqlite:///:memory:"),
    ],
)
def test_database_url_uses_the_async_driver(given: str, expected: str) -> None:
    assert async_database_url(given) == expected


def test_engine_applies_the_pool_budget() -> None:
    settings = ServiceSettings(
        service_name="order-service",
        database_url="postgresql://u:p@postgres:5432/order_db",
        db_pool_size=3,
        db_max_overflow=1,
    )
    engine = create_engine(settings)
    try:
        assert engine.url.drivername == "postgresql+asyncpg"
        assert engine.pool.size() == 3
        assert engine.pool._max_overflow == 1
    finally:
        asyncio.run(engine.dispose())
