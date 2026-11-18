"""Health endpoints of the Restaurant service (SAD 13.2, `contracts/openapi/restaurant.yaml`)."""

from fastapi.testclient import TestClient

from platform_lib.background import Connect
from platform_lib.db import create_engine
from platform_lib.settings import ServiceSettings
from restaurant_service.api.app import create_restaurant_app


class FakeConnection:
    is_closed = False

    async def close(self) -> None:
        self.is_closed = True


async def connect_ok(url: str) -> FakeConnection:
    return FakeConnection()


async def connect_refused(url: str) -> FakeConnection:
    raise ConnectionRefusedError(url)


class FakeRelay:
    """Stands in for the outbox relay supervisor; no RabbitMQ in unit tests."""

    def __init__(self) -> None:
        self.events: list[str] = []

    def start(self) -> None:
        self.events.append("start")

    async def stop(self) -> None:
        self.events.append("stop")


def _settings(rabbitmq_url: str | None) -> ServiceSettings:
    return ServiceSettings(
        service_name="restaurant-service",
        database_url="sqlite+aiosqlite://",
        rabbitmq_url=rabbitmq_url,
    )


def _client(
    connect: Connect, rabbitmq_url: str | None = "amqp://x@broker/", relay: FakeRelay | None = None
) -> TestClient:
    settings = _settings(rabbitmq_url)
    app = create_restaurant_app(
        settings,
        engine=create_engine(settings),
        broker_connect=connect,
        relay=relay or FakeRelay(),
        configure_logs=False,
    )
    return TestClient(app)


def _wait_ready(client: TestClient) -> dict:
    # The broker connects in a background task started by the lifespan; poll briefly.
    for _ in range(50):
        response = client.get("/health/ready")
        if response.status_code == 200:
            return response.json()
    return response.json()


def test_live_is_ok() -> None:
    with _client(connect_ok) as client:
        response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_when_database_and_broker_are_reachable() -> None:
    with _client(connect_ok) as client:
        body = _wait_ready(client)
    assert body == {"status": "ok", "checks": {"database": "ok", "broker": "ok"}}


def test_not_ready_when_broker_is_unreachable() -> None:
    with _client(connect_refused) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "ok", "broker": "failed"},
    }


def test_not_ready_without_broker_url() -> None:
    with _client(connect_ok, rabbitmq_url=None) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["broker"] == "failed"


def test_health_response_echoes_correlation_id() -> None:
    with _client(connect_ok) as client:
        response = client.get("/health/live", headers={"X-Correlation-Id": "corr-123"})
    assert response.headers["X-Correlation-Id"] == "corr-123"


def test_lifespan_starts_and_stops_the_outbox_relay() -> None:
    relay = FakeRelay()
    with _client(connect_ok, relay=relay):
        assert relay.events == ["start"]
    assert relay.events == ["start", "stop"]


def test_default_relay_is_supervised_for_the_own_database() -> None:
    settings = _settings("amqp://x@broker/")
    app = create_restaurant_app(settings, engine=create_engine(settings), configure_logs=False)
    assert app.state.relay.name == "restaurant-service-relay"
