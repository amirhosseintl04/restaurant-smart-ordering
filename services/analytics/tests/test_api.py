"""Health endpoints and the background consumer lifecycle (SAD 13.2, F1-29).

Restart with backoff and the stop timeout are tested once in `platform_lib.background`.
"""

import time
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from analytics_service.api.app import build_app
from analytics_service.infrastructure.models import ProcessedEvent
from platform_lib.settings import ServiceSettings

AMQP = "amqp://guest:guest@localhost:5672/"


def test_health_live(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Correlation-Id"]


def test_health_ready_reports_missing_broker(client: TestClient) -> None:
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "ok", "broker": "failed"},
    }


def test_health_needs_no_tenant(client: TestClient) -> None:
    assert client.get("/health/live", headers={}).status_code == 200


def test_consumer_not_started_without_broker(client: TestClient) -> None:
    assert client.app.state.consumer.running is False


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.stopped = False

    async def __call__(self, settings, sessions, model, handlers, *, stop) -> None:
        self.calls.append((sessions, model, handlers))
        await stop.wait()
        self.stopped = True


def test_lifespan_runs_the_consumer_on_its_own_engine(engine: AsyncEngine) -> None:
    runner = FakeRunner()
    settings = ServiceSettings(
        service_name="analytics-service", database_url="sqlite://", rabbitmq_url=AMQP
    )
    app = build_app(
        settings,
        engine=engine,
        consumer_engine=engine,
        runner=runner,
        configure_logs=False,
    )
    with TestClient(app):
        for _ in range(100):
            if runner.calls:
                break
            time.sleep(0.01)  # the app runs on the TestClient's own loop
        assert app.state.consumer.running
        sessions, model, handlers = runner.calls[0]
        assert sessions is not app.state.sessions  # not the API session factory (F1-37)
        assert sessions.kw["bind"] is engine
        assert model is ProcessedEvent
        assert set(handlers) == set(app.state.handlers)
    assert runner.stopped
    assert not app.state.consumer.running
