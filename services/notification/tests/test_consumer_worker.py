"""Background consumer in the app lifespan: start, restart after failure, clean stop."""

import asyncio
import time
from typing import Any

from fastapi.testclient import TestClient

from notification_service.api.app import build_app
from notification_service.application.handlers import order_event_handlers
from notification_service.infrastructure.consumer import ConsumerWorker
from notification_service.infrastructure.models import ProcessedEvent
from platform_lib.settings import ServiceSettings

AMQP = "amqp://guest:guest@localhost:5672/"


def _settings(**overrides: Any) -> ServiceSettings:
    values = {"service_name": "notification-service", "database_url": "sqlite://"}
    return ServiceSettings(**(values | overrides))


class FakeRunner:
    """Fails `failures` times, then consumes until the stop event is set."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls: list[dict[str, Any]] = []
        self.stopped = False

    async def __call__(self, settings, sessions, model, handlers, *, stop) -> None:
        self.calls.append({"model": model, "handlers": handlers, "queue": settings.service_name})
        if len(self.calls) <= self.failures:
            raise ConnectionError("broker not up")
        await stop.wait()
        self.stopped = True


def test_worker_restarts_after_failures_and_stops_cleanly(sessions) -> None:
    runner = FakeRunner(failures=2)

    async def scenario() -> None:
        worker = ConsumerWorker(
            _settings(rabbitmq_url=AMQP),
            sessions,
            ProcessedEvent,
            order_event_handlers(),
            runner=runner,
            initial_backoff_s=0.01,
        )
        worker.start()
        for _ in range(200):
            if len(runner.calls) == 3:
                break
            await asyncio.sleep(0.01)
        assert worker.running
        await worker.stop(timeout_s=1)
        assert not worker.running

    asyncio.run(scenario())
    assert len(runner.calls) == 3
    assert runner.stopped
    assert runner.calls[0]["model"] is ProcessedEvent
    assert set(runner.calls[0]["handlers"]) == set(order_event_handlers())


def test_worker_cancels_a_runner_that_overruns_the_stop_timeout(sessions) -> None:
    cancelled = asyncio.Event()

    async def stubborn(*_: Any, stop: asyncio.Event) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def scenario() -> None:
        worker = ConsumerWorker(
            _settings(rabbitmq_url=AMQP), sessions, ProcessedEvent, {}, runner=stubborn
        )
        worker.start()
        await asyncio.sleep(0)
        await worker.stop(timeout_s=0.05)
        assert cancelled.is_set()
        assert not worker.running

    asyncio.run(scenario())


def test_worker_without_broker_url_does_not_start(sessions) -> None:
    runner = FakeRunner()

    async def scenario() -> None:
        worker = ConsumerWorker(_settings(), sessions, ProcessedEvent, {}, runner=runner)
        worker.start()
        assert not worker.running
        await worker.stop()

    asyncio.run(scenario())
    assert runner.calls == []


def test_app_lifespan_starts_and_stops_the_consumer(engine) -> None:
    runner = FakeRunner()
    app = build_app(
        _settings(rabbitmq_url=AMQP),
        engine=engine,
        consumer_engine=engine,
        connect_broker=False,
        runner=runner,
        configure_logs=False,
    )
    with TestClient(app):
        for _ in range(100):
            if runner.calls:
                break
            time.sleep(0.01)  # the app runs on the TestClient's own loop
        assert app.state.consumer.running
    assert runner.stopped
    assert not app.state.consumer.running
