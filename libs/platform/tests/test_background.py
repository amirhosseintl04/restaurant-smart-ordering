"""Background work in the web process: broker readiness, supervisors, lifespan (F1-29)."""

import asyncio
from typing import Any

import pytest

from platform_lib.background import (
    BrokerConnection,
    Supervisor,
    background_lifespan,
    consumer_supervisor,
    next_backoff,
    relay_supervisor,
)
from platform_lib.db import create_worker_engine
from platform_lib.settings import ServiceSettings

AMQP = "amqp://guest:guest@localhost:5672/"


def _settings(**overrides: Any) -> ServiceSettings:
    values: dict[str, Any] = {"service_name": "demo-service", "database_url": "sqlite://"}
    return ServiceSettings(**(values | overrides))


class FakeConnection:
    def __init__(self) -> None:
        self.is_closed = False

    async def close(self) -> None:
        self.is_closed = True


async def _until(predicate, attempts: int = 300) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


def test_backoff_doubles_up_to_the_cap() -> None:
    assert next_backoff(1.0, 30.0) == 2.0
    assert next_backoff(20.0, 30.0) == 30.0


def test_broker_connection_retries_until_connected_and_closes() -> None:
    attempts: list[str] = []
    connection = FakeConnection()

    async def connect(url: str) -> FakeConnection:
        attempts.append(url)
        if len(attempts) < 3:
            raise ConnectionRefusedError(url)
        return connection

    async def scenario() -> None:
        broker = BrokerConnection(AMQP, connect=connect, initial_backoff_s=0.01)
        check = broker.check()
        broker.start()
        assert await check() is False
        await _until(lambda: broker.connection is not None)
        assert await check() is True
        await broker.stop()
        assert broker.connection is None
        assert await check() is False

    asyncio.run(scenario())
    assert attempts == [AMQP] * 3
    assert connection.is_closed


def test_broker_connection_without_url_never_connects() -> None:
    async def connect(url: str) -> FakeConnection:  # pragma: no cover - must not be called
        raise AssertionError(url)

    async def scenario() -> None:
        broker = BrokerConnection(None, connect=connect)
        broker.start()
        assert await broker.check()() is False
        await broker.stop()

    asyncio.run(scenario())


def test_supervisor_restarts_after_failures_and_stops_cleanly() -> None:
    attempts: list[int] = []
    stopped = asyncio.Event()

    async def run(stop: asyncio.Event) -> None:
        attempts.append(len(attempts))
        if len(attempts) < 3:
            raise ConnectionError("broker down")
        await stop.wait()
        stopped.set()

    async def scenario() -> None:
        supervisor = Supervisor("demo", run, initial_backoff_s=0.01, max_backoff_s=0.02)
        supervisor.start()
        await _until(lambda: len(attempts) == 3)
        assert supervisor.running
        await supervisor.stop()
        assert not supervisor.running

    asyncio.run(scenario())
    assert stopped.is_set()


def test_supervisor_restarts_a_run_that_returns_on_its_own() -> None:
    calls: list[int] = []

    async def run(stop: asyncio.Event) -> None:
        calls.append(1)

    async def scenario() -> None:
        supervisor = Supervisor("demo", run, initial_backoff_s=0.01)
        supervisor.start()
        await _until(lambda: len(calls) >= 2)
        await supervisor.stop()

    asyncio.run(scenario())


def test_supervisor_cancels_a_run_that_overruns_the_stop_timeout() -> None:
    cancelled = asyncio.Event()

    async def run(stop: asyncio.Event) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def scenario() -> None:
        supervisor = Supervisor("demo", run, stop_timeout_s=0.05)
        supervisor.start()
        await asyncio.sleep(0)
        await supervisor.stop()
        assert cancelled.is_set()
        assert not supervisor.running

    asyncio.run(scenario())


def test_disabled_supervisor_and_stop_without_start_are_no_ops() -> None:
    async def run(stop: asyncio.Event) -> None:  # pragma: no cover - must not be called
        raise AssertionError

    async def scenario() -> None:
        supervisor = Supervisor("demo", run, enabled=False)
        supervisor.start()
        assert not supervisor.running
        await supervisor.stop()
        await Supervisor("idle", run).stop()

    asyncio.run(scenario())


class FakeConsumerRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.stopped = False

    async def __call__(self, settings, sessions, model, handlers, *, stop) -> None:
        self.calls.append((settings, sessions, model, handlers))
        await stop.wait()
        self.stopped = True


def test_consumer_supervisor_passes_the_handlers_to_the_runner() -> None:
    runner = FakeConsumerRunner()
    settings = _settings(rabbitmq_url=AMQP)
    sessions = object()
    model = object()

    async def handler(session, envelope) -> None:  # pragma: no cover - not dispatched
        return None

    async def scenario() -> None:
        supervisor = consumer_supervisor(
            settings, sessions, model, {"OrderCreated": handler}, runner=runner
        )
        assert supervisor.name == "demo-service-consumer"
        supervisor.start()
        await _until(lambda: runner.calls)
        await supervisor.stop()

    asyncio.run(scenario())
    assert runner.calls == [(settings, sessions, model, {"OrderCreated": handler})]
    assert runner.stopped


def test_consumer_supervisor_is_disabled_without_broker_url() -> None:
    runner = FakeConsumerRunner()

    async def scenario() -> None:
        supervisor = consumer_supervisor(_settings(), object(), object(), {}, runner=runner)
        supervisor.start()
        assert not supervisor.running

    asyncio.run(scenario())
    assert runner.calls == []


def test_relay_supervisor_runs_the_relay_until_stopped() -> None:
    seen: list[ServiceSettings] = []

    async def runner(settings: ServiceSettings, *, stop: asyncio.Event) -> None:
        seen.append(settings)
        await stop.wait()

    settings = _settings(rabbitmq_url=AMQP)

    async def scenario() -> None:
        supervisor = relay_supervisor(settings, runner=runner)
        assert supervisor.name == "demo-service-relay"
        supervisor.start()
        await _until(lambda: seen)
        assert supervisor.running
        await supervisor.stop()
        assert not supervisor.running

    asyncio.run(scenario())
    assert seen == [settings]


@pytest.mark.parametrize(
    "overrides", [{}, {"rabbitmq_url": AMQP, "database_url": None}], ids=["no-broker", "no-db"]
)
def test_relay_supervisor_is_disabled_without_broker_or_database(overrides) -> None:
    async def runner(settings, *, stop) -> None:  # pragma: no cover - must not be called
        raise AssertionError

    async def scenario() -> None:
        supervisor = relay_supervisor(_settings(**overrides), runner=runner)
        supervisor.start()
        assert not supervisor.running

    asyncio.run(scenario())


class Recorder:
    def __init__(self, name: str, log: list[str], fail_stop: bool = False) -> None:
        self.name = name
        self.log = log
        self.fail_stop = fail_stop

    def start(self) -> None:
        self.log.append(f"start {self.name}")

    async def stop(self) -> None:
        self.log.append(f"stop {self.name}")
        if self.fail_stop:
            raise RuntimeError("boom")


class FakeEngine:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def dispose(self) -> None:
        self.log.append("dispose")


def test_background_lifespan_starts_in_order_and_stops_in_reverse() -> None:
    log: list[str] = []

    async def scenario() -> None:
        components = (Recorder("broker", log, fail_stop=True), Recorder("relay", log))
        async with background_lifespan(*components, dispose=[FakeEngine(log)]):
            log.append("serving")

    asyncio.run(scenario())
    assert log == [
        "start broker",
        "start relay",
        "serving",
        "stop relay",
        "stop broker",
        "dispose",
    ]


def test_worker_engine_uses_one_connection_on_postgresql() -> None:
    engine = create_worker_engine(_settings(database_url="postgresql://u:p@db:5432/demo_db"))
    try:
        assert engine.pool.size() == 1
        assert engine.pool._max_overflow == 0  # noqa: SLF001 - no public accessor
    finally:
        asyncio.run(engine.dispose())


def test_worker_engine_keeps_the_sqlite_default_pool() -> None:
    engine = create_worker_engine(_settings(database_url="sqlite+aiosqlite://"))
    asyncio.run(engine.dispose())


def test_failed_first_connect_leaves_no_reconnect_task() -> None:
    from platform_lib.topology import connect

    async def scenario() -> None:
        with pytest.raises(Exception):  # noqa: B017 - refused or unreachable, either is fine
            await connect("amqp://guest:guest@127.0.0.1:1/")
        await asyncio.sleep(0)
        leftovers = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert leftovers == []

    asyncio.run(scenario())
