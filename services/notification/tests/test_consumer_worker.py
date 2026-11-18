"""Background consumer in the app lifespan (F1-29): wired to the order handlers, clean stop.

Restart with backoff and the stop timeout are tested once in `platform_lib.background`.
"""

import time
from typing import Any

from fastapi.testclient import TestClient

from notification_service.api.app import build_app
from notification_service.application.handlers import order_event_handlers
from notification_service.infrastructure.models import ProcessedEvent
from platform_lib.settings import ServiceSettings

AMQP = "amqp://guest:guest@localhost:5672/"


def _settings(**overrides: Any) -> ServiceSettings:
    values = {"service_name": "notification-service", "database_url": "sqlite://"}
    return ServiceSettings(**(values | overrides))


class FakeRunner:
    """Consumes until the stop event is set."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.stopped = False

    async def __call__(self, settings, sessions, model, handlers, *, stop) -> None:
        self.calls.append({"model": model, "handlers": handlers, "queue": settings.service_name})
        await stop.wait()
        self.stopped = True


def _app(engine, runner: FakeRunner, **overrides: Any):
    return build_app(
        _settings(**overrides),
        engine=engine,
        consumer_engine=engine,
        connect_broker=False,
        runner=runner,
        configure_logs=False,
    )


def test_app_lifespan_starts_and_stops_the_consumer(engine) -> None:
    runner = FakeRunner()
    app = _app(engine, runner, rabbitmq_url=AMQP)
    with TestClient(app):
        for _ in range(100):
            if runner.calls:
                break
            time.sleep(0.01)  # the app runs on the TestClient's own loop
        assert app.state.consumer.running
    assert runner.stopped
    assert not app.state.consumer.running
    assert runner.calls[0]["model"] is ProcessedEvent
    assert set(runner.calls[0]["handlers"]) == set(order_event_handlers())


def test_consumer_does_not_start_without_broker_url(engine) -> None:
    runner = FakeRunner()
    app = _app(engine, runner)
    with TestClient(app):
        assert not app.state.consumer.running
    assert runner.calls == []
