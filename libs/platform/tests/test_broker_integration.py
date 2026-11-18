"""Relay and consumer against a real PostgreSQL and RabbitMQ (I1-05, F1-16; SAD 6.3, 7.3).

Skipped automatically when either server is unreachable. Start them with the dev override:

    docker compose --env-file .env.example -f deploy/docker-compose.yml \\
        -f deploy/docker-compose.dev.yml -p i105-verify up -d postgres rabbitmq

Defaults use the `.env.example` placeholders; override with `PLATFORM_IT_DATABASE_URL`
(a superuser URL, a throw-away database is created and dropped), `PLATFORM_IT_RABBITMQ_URL`
and `PLATFORM_IT_RABBITMQ_CONTAINER` (restarted by the broker-restart test). Every test uses
its own exchange and queues with short TTLs; the real topology is never changed.
"""

import asyncio
import os
import shutil
import subprocess
import uuid
from collections.abc import Awaitable, Callable

import aio_pika
import asyncpg
import pytest
from sqlalchemy import String, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.consumer import run_consumer
from platform_lib.db import session_factory
from platform_lib.envelope import EventEnvelope
from platform_lib.outbox import OutboxMixin, ProcessedEventMixin, add_to_outbox
from platform_lib.relay import OutboxRelay, RelayOutbox, run_relay
from platform_lib.settings import ServiceSettings
from platform_lib.topology import (
    RETRY_COUNT_HEADER,
    RETRY_DELAYS,
    ConsumerQueue,
    RetryDelay,
    declare_consumer_topology,
    dlq_name,
    retry_queue_names,
)

ADMIN_URL = os.environ.get(
    "PLATFORM_IT_DATABASE_URL", "postgresql://postgres:change-me@127.0.0.1:5432/postgres"
)
AMQP_URL = os.environ.get("PLATFORM_IT_RABBITMQ_URL", "amqp://app:change-me@127.0.0.1:5672/")
RABBITMQ_CONTAINER = os.environ.get("PLATFORM_IT_RABBITMQ_CONTAINER", "i105-verify-rabbitmq-1")
SHORT_DELAYS = tuple(RetryDelay(d.suffix, 300) for d in RETRY_DELAYS)


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def _reachable() -> str | None:
    try:
        connection = await asyncio.wait_for(asyncpg.connect(_plain(ADMIN_URL)), 5)
        await connection.close()
    except Exception as exc:  # noqa: BLE001
        return f"PostgreSQL unreachable: {exc!r}"
    try:
        broker = await asyncio.wait_for(aio_pika.connect(AMQP_URL), 5)
        await broker.close()
    except Exception as exc:  # noqa: BLE001
        return f"RabbitMQ unreachable: {exc!r}"
    return None


_REASON = asyncio.run(_reachable())
pytestmark = pytest.mark.skipif(_REASON is not None, reason=_REASON or "")


class Base(DeclarativeBase):
    pass


class ProcessedEvent(ProcessedEventMixin, Base):
    pass


class Delivery(Base):
    __tablename__ = "deliveries"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    order_id: Mapped[str] = mapped_column(String(64))


def _event(n: int, event_type: str = "OrderCreated") -> EventEnvelope:
    return EventEnvelope.new(
        event_type=event_type,
        data={"order_id": f"ord_{n}"},
        producer="order-service",
        tenant_id="rest_42",
        correlation_id=f"c-it-{n}",
    )


def with_database[T](scenario: Callable[[str], Awaitable[T]]) -> T:
    """Run `scenario(database_url)` against a fresh database that is dropped afterwards."""

    async def main() -> T:
        name = f"platform_it_{uuid.uuid4().hex[:12]}"
        admin = await asyncpg.connect(_plain(ADMIN_URL))
        await admin.execute(f'CREATE DATABASE "{name}"')
        base, _, _ = ADMIN_URL.rpartition("/")
        url = f"{base}/{name}".replace("postgresql://", "postgresql+asyncpg://", 1)
        engine = create_async_engine(url)
        async with engine.begin() as connection:
            await connection.run_sync(RelayOutbox.metadata.create_all)
            await connection.run_sync(Base.metadata.create_all)
        await engine.dispose()
        try:
            return await scenario(url)
        finally:
            await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            await admin.close()

    return asyncio.run(main())


async def _stage(sessions: async_sessionmaker[AsyncSession], events: list[EventEnvelope]) -> None:
    async with sessions() as session, session.begin():
        for event in events:
            add_to_outbox(session, RelayOutbox, event)


async def _unpublished(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as session:
        return (
            await session.scalar(
                select(func.count())
                .select_from(RelayOutbox)
                .where(RelayOutbox.published_at.is_(None))
            )
            or 0
        )


async def _eventually(check: Callable[[], Awaitable[bool]], timeout: float) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not await check():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.2)


async def _drain(channel: aio_pika.abc.AbstractChannel, queue_name: str) -> list:
    queue = await channel.declare_queue(queue_name, passive=True)
    messages = []
    while (message := await queue.get(fail=False, no_ack=True)) is not None:
        messages.append(message)
    return messages


async def _count(channel: aio_pika.abc.AbstractChannel, queue_name: str) -> int:
    queue = await channel.declare_queue(queue_name, passive=True)
    # A robust channel caches passive declarations; declare again for a fresh count.
    return (await queue.declare()).message_count or 0


def _settings(database_url: str, exchange: str) -> ServiceSettings:
    return ServiceSettings(
        service_name="order-service",
        database_url=database_url,
        rabbitmq_url=AMQP_URL,
        events_exchange=exchange,
        outbox_poll_interval=0.2,
        outbox_batch_size=5,
        consumer_prefetch=5,
    )


# Relay ----------------------------------------------------------------------------------


def test_two_relays_never_publish_the_same_row() -> None:
    """FOR UPDATE SKIP LOCKED: concurrent relays split the rows, none is sent twice."""
    sent: list[str] = []

    class SlowPublisher:
        async def publish(self, row: OutboxMixin) -> None:
            await asyncio.sleep(0.005)
            sent.append(str(row.event_id))

    async def scenario(url: str) -> None:
        engine = create_async_engine(url, pool_size=4)
        sessions = session_factory(engine)
        events = [_event(n) for n in range(60)]
        await _stage(sessions, events)
        relays = [OutboxRelay(sessions, RelayOutbox, SlowPublisher(), batch_size=7) for _ in "ab"]

        async def drain(relay: OutboxRelay) -> int:
            total = 0
            while (result := await relay.publish_batch()).published:
                total += result.published
            return total

        totals = await asyncio.gather(*(drain(r) for r in relays))
        assert await _unpublished(sessions) == 0
        await engine.dispose()
        assert sorted(sent) == sorted(str(e.event_id) for e in events)
        assert len(set(sent)) == len(sent) == 60
        assert all(t > 0 for t in totals), totals  # both relays did work

    with_database(scenario)


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not available")
def test_relay_publishes_each_row_exactly_once_across_a_broker_restart() -> None:
    """Backlog I1-05 acceptance: restart RabbitMQ while the relay runs; no loss, no duplicate."""
    found = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"name=^{RABBITMQ_CONTAINER}$"],
        capture_output=True,
        text=True,
        check=False,
    )
    if not found.stdout.strip():
        pytest.skip(f"container {RABBITMQ_CONTAINER} not running")
    suffix = uuid.uuid4().hex[:8]
    exchange_name = f"it.events.{suffix}"
    queue_name = f"it.relay.{suffix}"

    async def scenario(url: str) -> None:
        setup = await aio_pika.connect(AMQP_URL)
        channel = await setup.channel()
        exchange = await channel.declare_exchange(
            exchange_name, aio_pika.ExchangeType.TOPIC, durable=True
        )
        queue = await channel.declare_queue(queue_name, durable=True)
        await queue.bind(exchange, routing_key="#")
        await setup.close()

        engine = create_async_engine(url)
        sessions = session_factory(engine)
        before = [_event(n) for n in range(10)]
        during = [_event(n) for n in range(10, 20)]
        stop = asyncio.Event()
        relay = asyncio.create_task(
            run_relay(_settings(url, exchange_name), stop=stop, declare_consumer_queues=False)
        )
        await _stage(sessions, before)

        async def all_sent() -> bool:
            return await _unpublished(sessions) == 0

        await _eventually(all_sent, 15)
        restart = asyncio.create_task(
            asyncio.to_thread(subprocess.run, ["docker", "restart", RABBITMQ_CONTAINER], check=True)
        )
        await asyncio.sleep(1.0)  # the broker is going down
        await _stage(sessions, during)  # staged while the broker restarts
        await restart
        await _eventually(all_sent, 90)
        stop.set()
        await asyncio.wait_for(relay, 30)
        async with sessions() as session:
            attempts = list(await session.scalars(select(RelayOutbox.attempts)))
        await engine.dispose()

        broker = await aio_pika.connect_robust(AMQP_URL)
        try:
            channel = await broker.channel()
            ids = [m.message_id for m in await _drain(channel, queue_name)]
            await channel.queue_delete(queue_name)
            await channel.exchange_delete(exchange_name)
        finally:
            await broker.close()
        expected = sorted(str(e.event_id) for e in before + during)
        print(f"published={len(ids)} unique={len(set(ids))} max_attempts={max(attempts)}")
        assert sorted(ids) == expected  # every row once: nothing lost, nothing duplicated
        assert max(attempts) > 1  # the relay did hit the outage and retried

    with_database(scenario)


# Consumer -------------------------------------------------------------------------------


def _consumer_case(
    handlers: dict,
    publish: list[bytes],
    until: Callable[[aio_pika.abc.AbstractChannel, str], Awaitable[bool]],
) -> Callable[[str], Awaitable[dict]]:
    suffix = uuid.uuid4().hex[:8]
    exchange_name = f"it.events.{suffix}"
    queue = ConsumerQueue(f"it.consumer.{suffix}.q", "it-consumer", ())

    async def scenario(url: str) -> dict:
        broker = await aio_pika.connect_robust(AMQP_URL)
        channel = await broker.channel()
        await declare_consumer_topology(channel, queue, exchange_name, delays=SHORT_DELAYS)
        engine = create_async_engine(url)
        sessions = session_factory(engine)
        stop = asyncio.Event()
        runner = asyncio.create_task(
            run_consumer(
                _settings(url, exchange_name),
                sessions,
                ProcessedEvent,
                handlers,
                stop=stop,
                queue=queue,
                declare_topology=False,
            )
        )
        try:
            for body in publish:
                await channel.default_exchange.publish(
                    aio_pika.Message(body, delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
                    routing_key=queue.name,
                )

            async def done() -> bool:
                return await until(channel, queue.name)

            await _eventually(done, 30)
            stop.set()
            await asyncio.wait_for(runner, 30)
            result = {
                "main": await _count(channel, queue.name),
                "retry": [await _count(channel, q) for q in retry_queue_names(queue.name)],
                "dlq": await _drain(channel, dlq_name(queue.name)),
            }
            async with sessions() as session:
                result["deliveries"] = await session.scalar(
                    select(func.count()).select_from(Delivery)
                )
                result["processed"] = await session.scalar(
                    select(func.count()).select_from(ProcessedEvent)
                )
            return result
        finally:
            stop.set()
            if not runner.done():
                runner.cancel()
            for name in [queue.name, *retry_queue_names(queue.name), dlq_name(queue.name)]:
                await channel.queue_delete(name)
            await channel.exchange_delete(exchange_name)
            await broker.close()
            await engine.dispose()

    return scenario


def test_failing_handler_walks_the_three_retry_queues_to_the_dlq() -> None:
    attempts: list[float] = []

    async def failing(session: AsyncSession, envelope: EventEnvelope) -> None:
        attempts.append(asyncio.get_running_loop().time())
        raise ConnectionError("Bale API unavailable")

    async def dlq_has_two(channel: aio_pika.abc.AbstractChannel, queue: str) -> bool:
        return await _count(channel, dlq_name(queue)) == 2

    event = _event(1)
    result = with_database(
        _consumer_case(
            {"OrderCreated": failing}, [event.to_bytes(), b"not an envelope"], dlq_has_two
        )
    )
    assert len(attempts) == 4  # first delivery + three delayed retries, then the DLQ
    assert result["main"] == 0 and result["retry"] == [0, 0, 0]
    by_body = {m.body: m for m in result["dlq"]}
    failed = by_body[event.to_bytes()]
    assert failed.headers[RETRY_COUNT_HEADER] == 3
    assert failed.headers["x-last-error"] == "ConnectionError: Bale API unavailable"
    rejected = by_body[b"not an envelope"]  # invalid envelope: straight to the DLQ
    assert rejected.headers[RETRY_COUNT_HEADER] == 0
    assert rejected.headers["x-last-error"].startswith("invalid envelope:")
    assert result["deliveries"] == 0 and result["processed"] == 0


def test_duplicate_delivery_has_one_effect() -> None:
    async def record(session: AsyncSession, envelope: EventEnvelope) -> None:
        session.add(Delivery(tenant_id=envelope.tenant_id, order_id=envelope.data["order_id"]))

    calls: list[str] = []

    async def counting(session: AsyncSession, envelope: EventEnvelope) -> None:
        calls.append(str(envelope.event_id))
        await record(session, envelope)

    event = _event(2)
    other = _event(3)

    async def processed_two(channel: aio_pika.abc.AbstractChannel, queue: str) -> bool:
        return len(calls) == 2 and await _count(channel, queue) == 0

    result = with_database(
        _consumer_case(
            {"OrderCreated": counting},
            [event.to_bytes(), event.to_bytes(), other.to_bytes()],
            processed_two,
        )
    )
    assert sorted(calls) == sorted([str(event.event_id), str(other.event_id)])
    assert result["deliveries"] == 2 and result["processed"] == 2
    assert result["dlq"] == [] and result["retry"] == [0, 0, 0]
